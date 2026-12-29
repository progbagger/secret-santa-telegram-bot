import os
import shutil
import subprocess
import sys
from asyncio.subprocess import Process
from collections.abc import AsyncIterator, Iterator
from time import monotonic, sleep
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, OperationalError, connect

from tests.functional.bot_support import COMMAND, bot_environment
from tests.functional.chat_support import ChatServices
from tests.functional.http_support import run_process, serve_http


@pytest.fixture
async def services() -> AsyncIterator[ChatServices]:
    fakes = ChatServices()
    # A disconnected long poll must not take updates intended for the next process.
    async with serve_http(fakes.handle, handler_cancellation=True) as fakes.url:
        try:
            yield fakes
        finally:
            fakes.updates.put_nowait([])


@pytest.fixture
async def bot(services: ChatServices, postgres_environment: dict[str, str]) -> AsyncIterator[Process]:
    async with run_process(COMMAND, bot_environment(services.url) | postgres_environment) as process:
        yield process


@pytest.fixture
async def bot_postgres(postgres_environment: dict[str, str]) -> AsyncIterator[AsyncConnection]:
    async with await AsyncConnection.connect(
        host=postgres_environment["POSTGRES_HOST"],
        port=postgres_environment["POSTGRES_PORT"],
        dbname=postgres_environment["POSTGRES_DB"],
        user=postgres_environment["POSTGRES_USER"],
        password=postgres_environment["POSTGRES_PASSWORD"],
        autocommit=True,
    ) as connection:
        await connection.execute("TRUNCATE telegram_users")
        yield connection


@pytest.fixture(scope="session")
def postgres_environment() -> Iterator[dict[str, str]]:
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode:
        pytest.skip("Для функциональных тестов с PostgreSQL нужен работающий Docker")

    container_name = f"telegram-bot-postgres-test-{uuid4().hex}"
    settings = {
        "POSTGRES_DB": "bot_test",
        "POSTGRES_USER": "bot_test",
        "POSTGRES_PASSWORD": "test:/%password",
        "POSTGRES_HOST": "127.0.0.1",
    }

    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--detach",
                "--name",
                container_name,
                "--publish",
                "127.0.0.1::5432",
                "--env",
                "POSTGRES_DB",
                "--env",
                "POSTGRES_USER",
                "--env",
                "POSTGRES_PASSWORD",
                "postgres:18-alpine",
            ],
            env=os.environ | settings,
            check=True,
            timeout=180,
        )
        address = subprocess.check_output(["docker", "port", container_name, "5432/tcp"], text=True, timeout=10)
        settings["POSTGRES_PORT"] = address.strip().rsplit(":", 1)[1]
        _wait_for_postgres(settings)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=os.environ | settings,
            check=True,
            timeout=30,
        )
        yield settings
    finally:
        subprocess.run(["docker", "rm", "--force", container_name], capture_output=True, timeout=30)


def _wait_for_postgres(settings: dict[str, str]) -> None:
    deadline = monotonic() + 30
    while True:
        try:
            with connect(
                host=settings["POSTGRES_HOST"],
                port=settings["POSTGRES_PORT"],
                dbname=settings["POSTGRES_DB"],
                user=settings["POSTGRES_USER"],
                password=settings["POSTGRES_PASSWORD"],
                connect_timeout=2,
            ):
                return
        except OperationalError:
            if monotonic() >= deadline:
                raise
            sleep(0.25)
