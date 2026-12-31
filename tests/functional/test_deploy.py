import asyncio
import fcntl
import json
import shutil
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest

from tests.functional.bot_support import bot_environment
from tests.functional.compose_smoke import telegram
from tests.functional.http_support import serve_http

ROOT = Path(__file__).resolve().parents[2]
SERVE = """\
import runpy
import socket
import sys

code = runpy.run_path(sys.argv[1])
with socket.socket(fileno=0) as connection:
    raise SystemExit(code["serve"](connection, tuple(sys.argv[2:])))
"""
TEST_REVISION = "deploy_test"
TEST_MIGRATION_PATH = "migrations/versions/deploy_test.py"
TEST_MIGRATION_DOCKERFILE = f"COPY {TEST_MIGRATION_PATH} /app/migrations/versions/"
READ_REVISION = "SELECT version_num FROM alembic_version"
TEST_MIGRATION = """\
from alembic import op

revision = {revision!r}
down_revision = {parent!r}
branch_labels = None
depends_on = None

def upgrade():
    op.create_index("ix_deployment_test", "telegram_users", ["private_chat_id"])
    {finish}
"""


@dataclass(frozen=True)
class CommandResult:
    code: int
    output: str

    def success(self) -> str:
        assert self.code == 0, self.output
        return self.output.strip()


async def command(*args: str, directory: Path) -> CommandResult:
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=directory,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=180)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode is not None
    return CommandResult(process.returncode, output.decode())


@pytest.fixture(scope="session")
def base_image() -> Iterator[str]:
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode:
        pytest.skip("Для тестов деплоя нужен работающий Docker")
    image = f"deploy-test-{uuid4().hex}:baseline"
    try:
        result = subprocess.run(
            ["docker", "build", "--tag", image, str(ROOT)], capture_output=True, text=True, timeout=300
        )
        assert result.returncode == 0, result.stderr
        yield image
    finally:
        subprocess.run(["docker", "image", "rm", image], capture_output=True, timeout=30)


@dataclass
class Server:
    project: str
    directory: Path
    state_directory: Path
    upstream: Path
    base_image: str
    releases: list[str]

    async def commit(self, dockerfile: str, *, migration: str | None = None) -> str:
        (self.upstream / "Dockerfile").write_text(f"FROM {self.base_image}\n{dockerfile}\n")
        if migration is not None:
            parent = await self.sql(READ_REVISION)
            path = self.upstream / TEST_MIGRATION_PATH
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(TEST_MIGRATION.format(revision=TEST_REVISION, parent=parent, finish=migration))
        (await command("git", "add", ".", directory=self.upstream)).success()
        (await command("git", "commit", "-m", "Тестовый релиз", directory=self.upstream)).success()
        sha = (await command("git", "rev-parse", "HEAD", directory=self.upstream)).success()
        self.releases.append(sha)
        return sha

    async def deploy(self, sha: str) -> CommandResult:
        client, worker = socket.socketpair()
        with client, worker:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                SERVE,
                ROOT / "scripts/deploy-ssh.py",
                sys.executable,
                "-I",
                ROOT / "scripts/deploy.py",
                "--project",
                self.project,
                "--state-directory",
                self.state_directory,
                cwd=self.directory,
                stdin=worker.fileno(),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            worker.close()
            client.setblocking(False)
            reader, writer = await asyncio.open_connection(sock=client)
            try:
                writer.write(f"{sha}\n".encode())
                await writer.drain()
                writer.write_eof()
                response = await asyncio.wait_for(reader.read(), timeout=240)
                _, errors = await asyncio.wait_for(process.communicate(), timeout=10)
            finally:
                writer.close()
                await writer.wait_closed()
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        message, _, status = response.rpartition(b"\0")
        assert not errors, errors.decode()
        assert (process.returncode, status) in ((0, b"OK\n"), (1, b"ERROR\n")), response
        return CommandResult(
            0 if status == b"OK\n" else 1,
            message.decode(),
        )

    async def compose(self, *args: str) -> CommandResult:
        return await command("docker", "compose", "--project-name", self.project, *args, directory=self.directory)

    async def container(self, service: str, *, all_states: bool = False) -> str:
        flags = ("--all",) if all_states else ()
        return (await self.compose("ps", "--quiet", *flags, service)).success()

    async def inspect(self, container: str, fields: str) -> str:
        return (
            await command("docker", "container", "inspect", "--format", fields, container, directory=self.directory)
        ).success()

    async def sql(self, query: str) -> str:
        return (
            await self.compose(
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                "secret_santa_bot",
                "-d",
                "secret_santa_telegram_bot",
                "-Atc",
                query,
            )
        ).success()


@pytest.fixture
async def server(tmp_path: Path, base_image: str, request: pytest.FixtureRequest) -> AsyncIterator[Server]:
    upstream = tmp_path / "upstream"
    directory = tmp_path / "checkout"
    upstream.mkdir()
    project = f"deploy-{uuid4().hex}"
    server = Server(project, directory, tmp_path / "deploy-state", upstream, base_image, [])

    (await command("git", "init", "--initial-branch", "main", directory=upstream)).success()
    (await command("git", "config", "user.name", "Deploy Test", directory=upstream)).success()
    (await command("git", "config", "user.email", "deploy@example.test", directory=upstream)).success()
    for path in ("compose.yaml", ".dockerignore", ".gitignore", "scripts/deploy.py", "scripts/deploy-ssh.py"):
        destination = upstream / path
        destination.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / path, destination)
    await server.commit("LABEL deploy-test=baseline")
    (await command("git", "clone", str(upstream), str(directory), directory=tmp_path)).success()

    protected_config = directory / ".production" / "bot-proxy.json"
    protected_config.parent.mkdir()
    protected_config.write_text("{}")
    legacy = getattr(request, "param", False)
    if legacy:
        legacy_directory = tmp_path / "legacy"
        legacy_directory.mkdir()
        shutil.copyfile(protected_config, legacy_directory / protected_config.name)
    legacy_config = tmp_path / "legacy" / protected_config.name if legacy else protected_config
    proxy = {
        "image": base_image,
        "command": ["python", "-c", "import time; time.sleep(3600)"],
        "healthcheck": {"test": ["CMD", "test", "-r", "/tmp/bot-proxy.json"], "interval": "1s", "timeout": "2s"},
        "volumes": [f"{legacy_config}:/tmp/bot-proxy.json:ro"],
    }
    if sys.platform == "linux":
        proxy["extra_hosts"] = ["host.docker.internal:host-gateway"]
    override = {
        "services": {
            "proxy": proxy,
            "bot": {"network_mode": "service:proxy", "depends_on": {"proxy": {"condition": "service_started"}}},
        },
    }
    (directory / "compose.override.yaml").write_text(json.dumps(override))
    with (directory / ".git/info/exclude").open("a") as file:
        file.write("\n/compose.override.yaml\n")

    image = (
        await command("docker", "image", "inspect", "--format", "{{.Id}}", base_image, directory=tmp_path)
    ).success()
    async with serve_http(telegram, host="0.0.0.0") as fake_url:
        settings = bot_environment(fake_url.replace("0.0.0.0", "host.docker.internal")) | {
            "BOT_IMAGE": image,
            "POSTGRES_PASSWORD": "deploy-functional-test",
        }
        (directory / ".env").write_text("\n".join(f"{key}={value}" for key, value in settings.items()) + "\n")
        try:
            (await server.compose("up", "--no-build", "--wait", "--wait-timeout", "75")).success()
            if legacy:
                proxy["volumes"] = [f"{protected_config}:/tmp/bot-proxy.json:ro"]
                (directory / "compose.override.yaml").write_text(json.dumps(override))
            yield server
        finally:
            (await server.compose("down", "--volumes", "--remove-orphans")).success()
            await command(
                "docker", "image", "rm", *[f"{project}-bot:{sha}" for sha in server.releases], directory=tmp_path
            )


@pytest.mark.parametrize("legacy_one_off", [False, True], ids=["regular", "legacy-one-off"])
async def test_deploy_builds_checked_commit_and_replaces_only_the_poller(server: Server, legacy_one_off: bool) -> None:
    # arrange
    old_bot, postgres, proxy = [await server.container(service) for service in ("bot", "postgres", "proxy")]
    if legacy_one_off:
        (await server.compose("stop", "bot")).success()
        name = f"{server.project}-release-bot"
        (await server.compose("run", "--detach", "--no-deps", "--pull", "never", "--name", name, "bot")).success()
        (await command("docker", "update", "--restart", "unless-stopped", name, directory=server.directory)).success()

    original_env = (server.directory / ".env").read_text()
    await server.sql(
        "INSERT INTO telegram_users (telegram_user_id, backend_user_id, private_chat_id) VALUES (11, 12, 13)"
    )
    original_user = await server.sql("SELECT * FROM telegram_users")
    sha = await server.commit(TEST_MIGRATION_DOCKERFILE, migration="pass")

    # act
    result = await server.deploy(sha)

    # assert
    assert f"Версия {sha} развёрнута" in result.success()
    bot = await server.container("bot")
    assert bot != old_bot
    assert await server.container("postgres") == postgres
    assert await server.container("proxy") == proxy
    assert await server.inspect(bot, "{{.Config.Image}}") == f"{server.project}-bot:{sha}"
    assert await server.inspect(bot, "{{.State.Health.Status}} {{.HostConfig.RestartPolicy.Name}}") == (
        "healthy unless-stopped"
    )
    assert await server.sql(READ_REVISION) == TEST_REVISION
    assert await server.sql("SELECT * FROM telegram_users") == original_user
    assert (server.directory / ".env").read_text() == original_env
    if legacy_one_off:
        assert await server.inspect(name, "{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}") == "exited no"


async def test_duplicate_and_stale_release_do_not_replace_the_running_bot(server: Server) -> None:
    # arrange
    (older,) = server.releases
    sha = await server.commit("LABEL deploy-test=new")
    (await server.deploy(sha)).success()
    bot = await server.container("bot")

    # act
    repeated = await server.deploy(sha)
    stale = await server.deploy(older)

    # assert
    assert "уже работает" in repeated.success()
    assert "Пропущен устаревший SHA" in stale.success()
    assert await server.container("bot") == bot


@pytest.mark.parametrize("server", [True], indirect=True)
async def test_cutover_moves_proxy_mount_and_keeps_it_for_later_deployments(server: Server) -> None:
    # arrange
    old_bot, postgres, old_proxy = [await server.container(service) for service in ("bot", "postgres", "proxy")]
    sha = await server.commit("LABEL deploy-test=cutover")

    # act
    (await server.deploy(sha)).success()
    proxy = await server.container("proxy")
    bot = await server.container("bot")
    later = await server.commit("LABEL deploy-test=later")
    (await server.deploy(later)).success()

    # assert
    assert proxy != old_proxy
    assert bot != old_bot
    mount = '{{range .Mounts}}{{if eq .Destination "/tmp/bot-proxy.json"}}{{.Source}} {{.RW}}{{end}}{{end}}'
    assert await server.inspect(proxy, mount) == f"{server.directory / '.production/bot-proxy.json'} false"
    assert await server.inspect(await server.container("bot"), "{{.HostConfig.NetworkMode}}") == f"container:{proxy}"
    assert await server.container("proxy") == proxy
    assert await server.container("postgres") == postgres


@pytest.mark.parametrize(
    ("dockerfile", "migration", "stage", "baseline_running"),
    [
        ("RUN false", None, "Сборка образа", True),
        (
            TEST_MIGRATION_DOCKERFILE,
            "raise RuntimeError('migration failed')",
            "Применение миграций",
            False,
        ),
        ('CMD ["false"]', None, "Запуск бота и проверка готовности", False),
    ],
    ids=["build", "migration", "startup"],
)
async def test_failed_release_reports_the_failing_stage(
    server: Server, dockerfile: str, migration: str | None, stage: str, baseline_running: bool
) -> None:
    # arrange
    bot, postgres, proxy = [await server.container(service) for service in ("bot", "postgres", "proxy")]
    original_revision = await server.sql(READ_REVISION)
    sha = await server.commit(dockerfile, migration=migration)

    # act
    result = await server.deploy(sha)

    # assert
    assert result.code == 1
    assert stage in result.output
    assert "Ошибка деплоя" in result.output
    assert "развёрнута" not in result.output
    assert await server.container("bot") == (bot if baseline_running else "")
    assert await server.container("postgres") == postgres
    assert await server.container("proxy") == proxy
    assert await server.sql(READ_REVISION) == original_revision


async def test_parallel_deploy_is_rejected_before_touching_containers(server: Server) -> None:
    # arrange
    bot = await server.container("bot")
    sha = await server.commit("LABEL deploy-test=parallel")
    directory = server.state_directory
    directory.mkdir()

    # act
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = await server.deploy(sha)

    # assert
    assert result.code == 1
    assert "Уже выполняется другая операция деплоя" in result.output
    assert await server.container("bot") == bot


async def test_deploy_rejects_a_commit_outside_main(server: Server) -> None:
    # arrange
    bot = await server.container("bot")
    (await command("git", "switch", "-c", "candidate", directory=server.upstream)).success()
    sha = await server.commit("LABEL deploy-test=unmerged")
    (await command("git", "fetch", "origin", "candidate", directory=server.directory)).success()

    # act
    result = await server.deploy(sha)

    # assert
    assert result.code == 1
    assert "SHA не принадлежит origin/main" in result.output
    assert await server.container("bot") == bot


async def test_socket_rejects_malformed_sha(server: Server) -> None:
    # arrange
    bot = await server.container("bot")

    # act
    result = await server.deploy("not-a-full-sha")

    # assert
    assert result.code == 1
    assert result.output.strip() == "Нужен один полный SHA"
    assert await server.container("bot") == bot
