import asyncio
import fcntl
import json
import shutil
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
TEST_MIGRATION = """\
from alembic import op

revision = "0002"
down_revision = "0001"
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
    upstream: Path
    base_image: str
    releases: list[str]

    async def commit(self, dockerfile: str, *, migration: str | None = None) -> str:
        (self.upstream / "Dockerfile").write_text(f"FROM {self.base_image}\n{dockerfile}\n")
        if migration is not None:
            path = self.upstream / "migrations" / "versions" / "0002_deploy_test.py"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(TEST_MIGRATION.format(finish=migration))
        (await command("git", "add", ".", directory=self.upstream)).success()
        (await command("git", "commit", "-m", "Тестовый релиз", directory=self.upstream)).success()
        sha = (await command("git", "rev-parse", "HEAD", directory=self.upstream)).success()
        self.releases.append(sha)
        return sha

    async def deploy(self, sha: str) -> CommandResult:
        return await command(
            sys.executable, "scripts/deploy.py", "--project", self.project, sha, directory=self.directory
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
async def server(tmp_path: Path, base_image: str) -> AsyncIterator[Server]:
    upstream = tmp_path / "upstream"
    directory = tmp_path / "checkout"
    upstream.mkdir()
    project = f"deploy-{uuid4().hex}"
    server = Server(project, directory, upstream, base_image, [])

    (await command("git", "init", "--initial-branch", "main", directory=upstream)).success()
    (await command("git", "config", "user.name", "Deploy Test", directory=upstream)).success()
    (await command("git", "config", "user.email", "deploy@example.test", directory=upstream)).success()
    for path in ("compose.yaml", ".dockerignore", ".gitignore", "scripts/deploy.py", "scripts/deploy-ssh.sh"):
        destination = upstream / path
        destination.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / path, destination)
    await server.commit("LABEL deploy-test=baseline")
    (await command("git", "clone", str(upstream), str(directory), directory=tmp_path)).success()

    proxy = {
        "image": base_image,
        "command": ["python", "-c", "import time; time.sleep(3600)"],
        "healthcheck": {"test": ["CMD", "true"], "interval": "1s", "timeout": "2s"},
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
    await server.sql("INSERT INTO telegram_users VALUES (11, 12, 13)")
    sha = await server.commit(
        "COPY migrations/versions/0002_deploy_test.py /app/migrations/versions/", migration="pass"
    )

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
    assert await server.sql("SELECT version_num FROM alembic_version") == "0002"
    assert await server.sql("SELECT * FROM telegram_users") == "11|12|13"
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


@pytest.mark.parametrize(
    ("dockerfile", "migration", "stage", "baseline_running"),
    [
        ("RUN false", None, "Сборка образа", True),
        (
            "COPY migrations/versions/0002_deploy_test.py /app/migrations/versions/",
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
    assert await server.sql("SELECT version_num FROM alembic_version") == "0001"


async def test_parallel_deploy_is_rejected_before_touching_containers(server: Server) -> None:
    # arrange
    bot = await server.container("bot")
    sha = await server.commit("LABEL deploy-test=parallel")
    directory = server.directory / ".production"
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
