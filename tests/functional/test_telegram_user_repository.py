import asyncio
import os
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from time import monotonic, sleep
from uuid import uuid4

import pytest
from psycopg import OperationalError, connect
from sqlalchemy import URL, text

from secret_santa_telegram_bot.repositories.postgres import connection, telegram_users
from secret_santa_telegram_bot.repositories.postgres.telegram_users import (
    TelegramUserLink,
    TelegramUserLinkConflictError,
)

pytestmark = pytest.mark.usefixtures("postgres")

LINK = TelegramUserLink(
    telegram_user_id=4_503_599_627_370_495,
    backend_user_id=9_000_000_000_000_000_000,
    private_chat_id=4_503_599_627_370_494,
)


@pytest.fixture(scope="session")
def migrated_postgres() -> Iterator[URL]:
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode:
        pytest.skip("Для функциональных тестов хранилища нужен работающий Docker")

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
        url = connection.database_url_from_environment(settings)
        _wait_for_postgres(url)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=os.environ | settings,
            check=True,
            timeout=30,
        )
        yield url
    finally:
        subprocess.run(["docker", "rm", "--force", container_name], capture_output=True, timeout=30)


def _wait_for_postgres(url: URL) -> None:
    deadline = monotonic() + 30
    while True:
        try:
            with connect(
                host=url.host,
                port=url.port,
                dbname=url.database,
                user=url.username,
                password=url.password,
                connect_timeout=2,
            ):
                return
        except OperationalError:
            if monotonic() >= deadline:
                raise
            sleep(0.25)


@pytest.fixture
async def postgres(migrated_postgres: URL) -> AsyncIterator[None]:
    async with connection.connect(migrated_postgres):
        async with connection.get_connection() as conn, conn.begin():
            await conn.execute(text("TRUNCATE telegram_users"))
        yield


async def test_saves_and_reads_64_bit_ids() -> None:
    # arrange
    link = LINK

    # act
    await telegram_users.save(link)

    # assert
    assert await telegram_users.get_by_telegram_user_id(link.telegram_user_id) == link
    assert await telegram_users.find_private_chat_id(link.backend_user_id) == link.private_chat_id


async def test_finds_no_link_or_chat_for_unknown_user() -> None:
    # arrange
    await telegram_users.save(LINK)

    # act
    link = await telegram_users.get_by_telegram_user_id(LINK.telegram_user_id - 1)
    private_chat_id = await telegram_users.find_private_chat_id(LINK.backend_user_id - 1)

    # assert
    assert link is None
    assert private_chat_id is None


async def test_fills_private_chat_when_it_is_confirmed() -> None:
    # arrange
    await telegram_users.save(replace(LINK, private_chat_id=None))
    missing_chat_id = await telegram_users.find_private_chat_id(LINK.backend_user_id)

    # act
    await telegram_users.save(LINK)

    # assert
    assert missing_chat_id is None
    assert await telegram_users.get_by_telegram_user_id(LINK.telegram_user_id) == LINK
    assert await telegram_users.find_private_chat_id(LINK.backend_user_id) == LINK.private_chat_id


@pytest.mark.parametrize("private_chat_id", [LINK.private_chat_id, None], ids=["known-chat", "omitted-chat"])
async def test_saves_same_link_again_without_losing_confirmed_chat(private_chat_id: int | None) -> None:
    # arrange
    await telegram_users.save(LINK)

    # act
    await telegram_users.save(replace(LINK, private_chat_id=private_chat_id))

    # assert
    assert await telegram_users.get_by_telegram_user_id(LINK.telegram_user_id) == LINK


async def test_saves_same_new_link_concurrently() -> None:
    # arrange
    link = LINK

    # act
    await asyncio.gather(*(telegram_users.save(link) for _ in range(8)))

    # assert
    assert await telegram_users.get_by_telegram_user_id(link.telegram_user_id) == link
    assert await telegram_users.find_private_chat_id(link.backend_user_id) == link.private_chat_id


@pytest.mark.parametrize(
    "conflicting_link",
    [
        replace(LINK, backend_user_id=1),
        replace(LINK, telegram_user_id=2),
        replace(LINK, private_chat_id=3),
    ],
    ids=["different-backend-user", "different-telegram-user", "different-confirmed-chat"],
)
async def test_rejects_conflicting_link_and_preserves_original(conflicting_link: TelegramUserLink) -> None:
    # arrange
    await telegram_users.save(LINK)

    # act
    with pytest.raises(TelegramUserLinkConflictError):
        await telegram_users.save(conflicting_link)

    # assert
    assert await telegram_users.get_by_telegram_user_id(LINK.telegram_user_id) == LINK
    assert await telegram_users.find_private_chat_id(LINK.backend_user_id) == LINK.private_chat_id
    assert await telegram_users.get_by_telegram_user_id(2) is None
    assert await telegram_users.find_private_chat_id(1) is None
