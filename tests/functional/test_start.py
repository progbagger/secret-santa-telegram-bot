import asyncio
import json

import pytest
from psycopg import AsyncConnection

from tests.functional.bot_support import BOT_USERNAME, COMMAND, bot_environment
from tests.functional.chat_support import (
    BACKEND_USER_ID,
    LOGIN,
    TELEGRAM_USER_ID,
    ChatServices,
    assert_main_menu_keyboard,
    button_data,
    open_menu,
    reply_markup,
)
from tests.functional.http_support import run_process

MENU = (
    "Привет! Я бот «Тайный Санта». Здесь можно создать игру, пригласить участников, "
    "управлять набором и провести жеребьёвку. Полученные приглашения можно принять или отклонить. "
    "После жеребьёвки каждый участник может узнать в личке, кому он дарит.\n\n"
)
TRY_AGAIN = "Сейчас не удалось открыть меню. Попробуйте отправить /start ещё раз."
EXPECTED_LINK = (TELEGRAM_USER_ID, BACKEND_USER_ID, TELEGRAM_USER_ID)


async def saved_links(connection: AsyncConnection) -> list[tuple[int, int, int | None]]:
    cursor = await connection.execute("SELECT telegram_user_id, backend_user_id, private_chat_id FROM telegram_users")
    return await cursor.fetchall()


@pytest.mark.usefixtures("bot")
async def test_first_start_registers_the_user_and_repeated_start_reuses_the_saved_link(
    services: ChatServices, bot_postgres: AsyncConnection
) -> None:
    # arrange
    original_username = "original_username"

    # act
    first_reply = await open_menu(services, username=original_username)
    first_links = await saved_links(bot_postgres)
    second_reply = await open_menu(services, username="changed_username")

    # assert
    assert first_reply["text"] == second_reply["text"] == MENU
    assert button_data(first_reply, "Создать игру") == button_data(second_reply, "Создать игру")
    assert button_data(first_reply, "Мои игры") == button_data(second_reply, "Мои игры")
    assert button_data(first_reply, "Приглашения") == button_data(second_reply, "Приглашения")
    assert int(first_reply["chat_id"]) == int(second_reply["chat_id"]) == TELEGRAM_USER_ID
    assert services.registrations == [{"login": LOGIN}]
    assert first_links == await saved_links(bot_postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_start_confirms_the_private_chat_for_an_existing_link(
    services: ChatServices, bot_postgres: AsyncConnection
) -> None:
    # arrange
    await bot_postgres.execute(
        "INSERT INTO telegram_users (telegram_user_id, backend_user_id) VALUES (%s, %s)",
        (TELEGRAM_USER_ID, BACKEND_USER_ID),
    )

    # act
    reply = await open_menu(services)

    # assert
    assert reply["text"] == MENU
    assert not services.registrations
    assert await saved_links(bot_postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_start_in_a_group_links_to_the_private_chat_without_registering(
    services: ChatServices, bot_postgres: AsyncConnection
) -> None:
    # arrange
    group_id = -1_000_123_456_789

    # act
    services.send_start(chat_id=group_id, chat_type="supergroup")
    reply = await services.next_reply()

    # assert
    assert int(reply["chat_id"]) == group_id
    assert reply["text"] == "Чтобы начать, откройте личный чат с ботом."
    markup = reply["reply_markup"]
    if isinstance(markup, str):
        markup = json.loads(markup)
    assert markup["inline_keyboard"][0][0]["url"] == f"https://t.me/{BOT_USERNAME}?start=register"
    assert not services.registrations
    assert not await saved_links(bot_postgres)


@pytest.mark.usefixtures("bot")
async def test_concurrent_start_commands_save_one_link_and_open_the_same_menu(
    services: ChatServices, bot_postgres: AsyncConnection
) -> None:
    # arrange
    services.registrations_in_parallel = asyncio.Barrier(2)

    # act
    services.send_start(count=2)
    replies = [await services.next_reply() for _ in range(4)]

    # assert
    menus = [reply["text"] for reply in replies if "inline_keyboard" in reply_markup(reply)]
    assert menus == [MENU, MENU]
    for reply in replies:
        if "keyboard" in reply_markup(reply):
            assert_main_menu_keyboard(reply)
    assert services.registrations == [{"login": LOGIN}, {"login": LOGIN}]
    assert services.users == {LOGIN: BACKEND_USER_ID}
    assert await saved_links(bot_postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_repeated_start_recovers_after_the_backend_registered_but_the_write_failed(
    services: ChatServices, bot_postgres: AsyncConnection
) -> None:
    # arrange
    await bot_postgres.execute("ALTER TABLE telegram_users ADD CONSTRAINT reject_registration CHECK (false)")

    # act
    try:
        services.send_start()
        first_reply = await services.next_reply()
        links_after_failure = await saved_links(bot_postgres)
    finally:
        await bot_postgres.execute("ALTER TABLE telegram_users DROP CONSTRAINT reject_registration")
    second_reply = await open_menu(services)

    # assert
    assert first_reply["text"] == TRY_AGAIN
    assert not links_after_failure
    assert second_reply["text"] == MENU
    assert services.registrations == [{"login": LOGIN}, {"login": LOGIN}]
    assert services.users == {LOGIN: BACKEND_USER_ID}
    assert await saved_links(bot_postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_start_suggests_retrying_when_the_backend_is_unavailable(
    services: ChatServices, bot_postgres: AsyncConnection
) -> None:
    # arrange
    services.backend_available = False

    # act
    services.send_start()
    reply = await services.next_reply()

    # assert
    assert reply["text"] == TRY_AGAIN
    assert services.registrations == [{"login": LOGIN}]
    assert not await saved_links(bot_postgres)


async def test_start_suggests_retrying_when_postgres_is_unavailable(services: ChatServices) -> None:
    # arrange
    config = bot_environment(services.url) | {
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": "1",
        "POSTGRES_PASSWORD": "unavailable-postgres-test",
    }

    # act
    async with run_process(COMMAND, config):
        services.send_start()
        reply = await services.next_reply()

    # assert
    assert reply["text"] == TRY_AGAIN
    assert not services.registrations
