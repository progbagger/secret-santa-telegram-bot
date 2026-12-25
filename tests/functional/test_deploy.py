import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from tests.functional.bot_support import bot_environment
from tests.functional.compose_smoke import telegram
from tests.functional.http_support import serve_http

ROOT = Path(__file__).resolve().parents[2]
EMPTY_CHECKSUM = hashlib.sha256(b"").hexdigest()

REVISION = """\
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

def upgrade():
    op.create_index("ix_release_test", "telegram_users", ["private_chat_id"])
    {after_upgrade}

def downgrade():
    op.drop_index("ix_release_test", table_name="telegram_users")
"""


@dataclass(frozen=True)
class CommandResult:
    code: int
    output: str

    def success(self) -> str:
        assert self.code == 0, self.output
        return self.output.strip()


async def command(*args: str, directory: Path, data: bytes = b"") -> CommandResult:
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=directory,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), timeout=180)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode is not None
    return CommandResult(process.returncode, output.decode())


@pytest.fixture(scope="session")
def deploy_images(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode:
        pytest.skip("Для тестов деплоя нужен работающий Docker")
    directory = tmp_path_factory.mktemp("deploy-images")
    prefix = f"deploy-test-{uuid4().hex}"
    images = {
        "baseline": f"{prefix}:baseline",
        "candidate": f"{prefix}:candidate",
        "migration": f"{prefix}:migration",
        "migration-failure": f"{prefix}:migration-failure",
        "startup-failure": f"{prefix}:startup-failure",
        "readiness-failure": f"{prefix}:readiness-failure",
        "readiness-pending": f"{prefix}:readiness-pending",
        "foreign-platform": f"{prefix}:foreign-platform",
    }

    def build(tag: str, context: Path, *options: str) -> None:
        result = subprocess.run(
            ["docker", "build", *options, "--tag", tag, str(context)], capture_output=True, text=True, timeout=300
        )
        assert result.returncode == 0, result.stderr

    try:
        build(images["baseline"], ROOT)
        dockerfiles = {
            "candidate": "LABEL deploy-test=candidate",
            "migration": "COPY 0002.py /app/migrations/versions/0002.py",
            "migration-failure": "COPY 0002.py /app/migrations/versions/0002.py",
            "startup-failure": 'CMD ["false"]',
            "readiness-failure": 'HEALTHCHECK --interval=1s --start-period=1s --retries=1 CMD ["false"]',
            "readiness-pending": 'HEALTHCHECK --interval=1s --start-period=1m --retries=1 CMD ["false"]',
        }
        for variant, instructions in dockerfiles.items():
            after_upgrade = "raise RuntimeError('migration test failure')" if variant == "migration-failure" else "pass"
            (directory / "0002.py").write_text(REVISION.format(after_upgrade=after_upgrade))
            (directory / "Dockerfile").write_text(f"FROM {images['baseline']}\n{instructions}\n")
            build(images[variant], directory)

        (directory / "Dockerfile").write_text("FROM scratch\nLABEL deploy-test=foreign-platform\n")
        build(images["foreign-platform"], directory, "--platform", "linux/386")

        yield {
            name: subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True, timeout=15
            ).strip()
            for name, tag in images.items()
        }
    finally:
        subprocess.run(["docker", "image", "rm", *images.values()], capture_output=True, timeout=30)


@dataclass
class Server:
    project: str
    directory: Path
    images: dict[str, str]

    @property
    def baseline(self) -> str:
        return f"{self.project}-bot-1"

    @property
    def candidate(self) -> str:
        return f"{self.project}-release-bot"

    def deploy_command(self, *args: str) -> tuple[str, ...]:
        return (
            sys.executable,
            "scripts/deploy.py",
            "--project",
            self.project,
            "--ready-timeout",
            "15",
            *args,
        )

    async def deploy(self, *args: str, data: bytes = b"") -> CommandResult:
        return await command(*self.deploy_command(*args), directory=self.directory, data=data)

    async def trial(self, variant: str) -> CommandResult:
        return await self.deploy("trial", "101", self.images[variant], EMPTY_CHECKSUM)

    async def compose(self, *args: str) -> CommandResult:
        return await command("docker", "compose", "--project-name", self.project, *args, directory=self.directory)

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

    async def containers(self) -> dict[str, tuple[str, str]]:
        names = (
            await command(
                "docker",
                "ps",
                "--all",
                "--filter",
                f"label=com.docker.compose.project={self.project}",
                "--filter",
                "label=com.docker.compose.service=bot",
                "--format",
                "{{.Names}}",
                directory=self.directory,
            )
        ).success()
        if not names:
            return {}
        output = await command(
            "docker",
            "inspect",
            "--format",
            "{{.Name}} {{.State.Status}} {{.HostConfig.RestartPolicy.Name}}",
            *names.splitlines(),
            directory=self.directory,
        )
        return {
            name.lstrip("/"): (state, restart) for name, state, restart in map(str.split, output.success().splitlines())
        }

    def rollback_policy(self, mode: str) -> None:
        (self.directory / "scripts" / "migration-rollback.json").write_text(json.dumps({"0001:0002": mode}))


@pytest.fixture
async def server(tmp_path: Path, deploy_images: dict[str, str]) -> AsyncIterator[Server]:
    project = f"deploy-{uuid4().hex}"
    server = Server(project, tmp_path, deploy_images)
    shutil.copyfile(ROOT / "compose.yaml", tmp_path / "compose.yaml")
    shutil.copytree(
        ROOT / "scripts",
        tmp_path / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    if sys.platform == "linux":
        (tmp_path / "compose.override.yaml").write_text(
            'services:\n  bot:\n    extra_hosts: ["host.docker.internal:host-gateway"]\n'
        )

    async with serve_http(telegram, host="0.0.0.0") as fake_url:
        settings = bot_environment(fake_url.replace("0.0.0.0", "host.docker.internal")) | {
            "BOT_IMAGE": deploy_images["baseline"],
            "POSTGRES_PASSWORD": "deploy-functional-test",
        }
        (tmp_path / ".env").write_text("\n".join(f"{key}={value}" for key, value in settings.items()) + "\n")
        try:
            (await server.compose("up", "--no-build", "--wait", "--wait-timeout", "75")).success()
            (await server.deploy("adopt", deploy_images["baseline"])).success()
            yield server
        finally:
            (await server.compose("down", "--volumes", "--remove-orphans")).success()
            references = [f"{project}-release:{image.removeprefix('sha256:')}" for image in deploy_images.values()]
            await command("docker", "image", "rm", *references, directory=tmp_path)


async def test_confirm_retires_stopped_container_and_repeating_image_is_a_no_op(server: Server) -> None:
    # arrange
    server.rollback_policy("compatible")
    (await server.trial("migration")).success()
    assert await server.containers() == {
        server.baseline: ("exited", "no"),
        server.candidate: ("running", "unless-stopped"),
    }
    assert await server.sql("SELECT version_num FROM alembic_version") == "0002"
    backup = server.directory / ".production" / "backups" / "101.dump"
    assert backup.read_bytes().startswith(b"PGDMP")

    # act
    assert (await server.deploy("confirm", "200")).code == 1
    (await server.deploy("confirm", "101")).success()
    (await server.deploy("confirm", "101")).success()
    repeated = await server.deploy("trial", "102", server.images["migration"], EMPTY_CHECKSUM)
    replayed = await server.trial("candidate")

    # assert
    assert "Образ уже подтверждён" in repeated.success()
    assert replayed.code == 1
    assert "уже завершён" in replayed.output
    assert await server.containers() == {server.candidate: ("running", "unless-stopped")}
    assert await server.sql("SELECT version_num FROM alembic_version") == "0002"
    assert not backup.with_name("102.dump").exists()
    (await command("docker", "image", "inspect", server.images["baseline"], directory=server.directory)).success()


@pytest.mark.parametrize(("mode", "after"), [("compatible", "0002"), ("downgrade", "0001")])
async def test_rollback_preserves_records_created_after_upgrade(server: Server, mode: str, after: str) -> None:
    # arrange
    server.rollback_policy(mode)
    (await server.trial("migration")).success()
    assert await server.sql("SELECT version_num FROM alembic_version") == "0002"
    await server.sql("INSERT INTO telegram_users VALUES (11, 12, 13)")

    # act
    (await server.deploy("rollback", "101")).success()
    (await server.deploy("rollback", "101")).success()

    # assert
    assert await server.containers() == {server.baseline: ("running", "unless-stopped")}
    assert await server.sql("SELECT version_num FROM alembic_version") == after
    assert await server.sql("SELECT * FROM telegram_users") == "11|12|13"


@pytest.mark.parametrize(
    ("variant", "failure"),
    [
        ("migration-failure", "Alembic upgrade завершился с ошибкой"),
        ("startup-failure", "running=false"),
        ("readiness-failure", "health=unhealthy"),
    ],
)
async def test_failed_trial_reports_error_and_restores_healthy_baseline(
    server: Server, variant: str, failure: str
) -> None:
    # arrange
    server.rollback_policy("downgrade")
    await server.sql("INSERT INTO telegram_users VALUES (11, 12, 13)")

    # act
    result = await server.trial(variant)

    # assert
    assert result.code == 1
    assert failure in result.output
    assert "Предыдущая версия восстановлена" in result.output
    assert await server.containers() == {server.baseline: ("running", "unless-stopped")}
    assert await server.sql("SELECT version_num FROM alembic_version") == "0001"
    assert await server.sql("SELECT * FROM telegram_users") == "11|12|13"


async def test_manual_policy_stops_trial_and_preserves_new_data_for_operator(server: Server) -> None:
    # arrange
    server.rollback_policy("manual")
    (await server.trial("migration")).success()
    await server.sql("INSERT INTO telegram_users VALUES (21, 22, 23)")

    # act
    result = await server.deploy("rollback", "101")

    # assert
    assert result.code == 1
    assert "требуется ручное восстановление" in result.output
    assert await server.containers() == {server.baseline: ("exited", "no"), server.candidate: ("exited", "no")}
    assert await server.sql("SELECT version_num FROM alembic_version") == "0002"
    assert await server.sql("SELECT * FROM telegram_users") == "21|22|23"
    assert (await server.trial("candidate")).code == 1


async def test_unknown_policy_does_not_change_database_or_stop_polling(server: Server) -> None:
    # arrange
    await server.sql("INSERT INTO telegram_users VALUES (11, 12, 13)")

    # act
    result = await server.trial("migration")

    # assert
    assert result.code == 1
    assert "не задана политика отката" in result.output
    assert await server.containers() == {server.baseline: ("running", "unless-stopped")}
    assert await server.sql("SELECT version_num FROM alembic_version") == "0001"
    assert await server.sql("SELECT * FROM telegram_users") == "11|12|13"


async def test_server_rejects_bad_archive_before_stopping_bot(server: Server) -> None:
    # arrange
    absent = "sha256:" + "0" * 64
    archive_path = server.directory / "image.tar"
    (
        await command(
            "docker",
            "image",
            "save",
            "--output",
            str(archive_path),
            server.images["candidate"],
            directory=server.directory,
        )
    ).success()
    archive = archive_path.read_bytes()

    # act
    bad_checksum = await server.deploy("trial", "101", absent, EMPTY_CHECKSUM, data=b"bad archive")
    wrong_image = await server.deploy(
        "trial",
        "102",
        absent,
        hashlib.sha256(archive).hexdigest(),
        data=archive,
    )

    # assert
    assert bad_checksum.code == wrong_image.code == 1
    assert "Контрольная сумма архива образа не совпала" in bad_checksum.output
    assert "Архив не содержит ожидаемый образ" in wrong_image.output
    assert await server.containers() == {server.baseline: ("running", "unless-stopped")}


async def test_server_rejects_cached_image_for_another_platform_before_stopping_bot(server: Server) -> None:
    # arrange
    image = server.images["foreign-platform"]
    assert (await server.deploy("has-image", image)).success() == "present"

    # act
    result = await server.trial("foreign-platform")

    # assert
    assert result.code == 1
    assert "Платформа образа linux/386 не совпадает" in result.output
    assert await server.containers() == {server.baseline: ("running", "unless-stopped")}
    assert await server.sql("SELECT version_num FROM alembic_version") == "0001"
    assert not (server.directory / ".production" / "backups").exists()


async def test_parallel_operation_is_rejected_and_interrupted_trial_can_be_rolled_back(server: Server) -> None:
    # arrange
    controller = await asyncio.create_subprocess_exec(
        *server.deploy_command("trial", "101", server.images["readiness-pending"], EMPTY_CHECKSUM),
        cwd=server.directory,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        deadline = monotonic() + 10
        expected = {server.baseline: ("exited", "no"), server.candidate: ("running", "no")}
        while await server.containers() != expected and monotonic() < deadline:
            await asyncio.sleep(0.2)
        assert await server.containers() == expected

        # act
        parallel = await server.deploy("rollback", "101")
    finally:
        if controller.returncode is None:
            controller.kill()
        await controller.communicate()
    rollback = await server.deploy("rollback", "101")

    # assert
    assert parallel.code == 1
    assert "Другой процесс уже управляет релизом" in parallel.output
    assert "Откат 101 завершён" in rollback.success()
    assert await server.containers() == {server.baseline: ("running", "unless-stopped")}
