import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
from sqlalchemy import text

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


@pytest.fixture
async def postgres(postgres_environment: dict[str, str]) -> AsyncIterator[None]:
    async with connection.connect(connection.database_url_from_environment(postgres_environment)):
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


async def test_username_lookup_tracks_updates_and_removal_without_changing_identity() -> None:
    # arrange
    await telegram_users.save(LINK)

    # act
    first = replace(LINK, telegram_username="old_username")
    second = replace(LINK, telegram_username="new_username")
    await telegram_users.save(first)
    first_matches = await telegram_users.find_by_username("old_username")
    await telegram_users.save(second)
    second_matches = await telegram_users.find_by_username("new_username")
    old_matches = await telegram_users.find_by_username("old_username")
    await telegram_users.save(LINK)

    # assert
    assert first_matches == [first]
    assert second_matches == [second]
    assert not old_matches
    assert not await telegram_users.find_by_username("new_username")
    assert await telegram_users.get_by_telegram_user_id(LINK.telegram_user_id) == LINK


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


@pytest.mark.parametrize("private_chat_id", [LINK.private_chat_id, None], ids=["known-chat", "omitted-chat"])
async def test_saves_same_new_link_concurrently(private_chat_id: int | None) -> None:
    # arrange
    link = LINK
    repeated = replace(link, private_chat_id=private_chat_id)

    # act
    await asyncio.gather(*(telegram_users.save(repeated) for _ in range(7)), telegram_users.save(link))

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
