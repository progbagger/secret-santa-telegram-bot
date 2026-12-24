import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import web
from psycopg import AsyncConnection

from tests.functional.bot_support import BOT_USERNAME, COMMAND, TELEGRAM_TOKEN, bot_environment, bot_identity
from tests.functional.http_support import run_process, serve_http

TELEGRAM_USER_ID = 4_503_599_627_370_495
BACKEND_USER_ID = 71
LOGIN = f"telegram:{TELEGRAM_USER_ID}"
MENU = "Главное меню «Тайного Санты».\nВы зарегистрированы."
TRY_AGAIN = "Сейчас не удалось открыть меню. Попробуйте отправить /start ещё раз."
EXPECTED_LINK = (TELEGRAM_USER_ID, BACKEND_USER_ID, TELEGRAM_USER_ID)


class StartServices:
    def __init__(self) -> None:
        self.url = ""
        self.updates: asyncio.Queue[list[dict[str, object]]] = asyncio.Queue()
        self.replies: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.registrations: list[dict[str, str]] = []
        self.users: dict[str, int] = {}
        self.registrations_in_parallel: asyncio.Barrier | None = None
        self.backend_available = True
        self._update_id = 0

    def send_start(
        self,
        *,
        username: str = "first_username",
        chat_id: int = TELEGRAM_USER_ID,
        chat_type: str = "private",
        count: int = 1,
    ) -> None:
        updates = []
        for _ in range(count):
            self._update_id += 1
            updates.append(
                {
                    "update_id": self._update_id,
                    "message": {
                        "message_id": self._update_id,
                        "date": 1_767_225_600,
                        "chat": {"id": chat_id, "type": chat_type},
                        "from": {"id": TELEGRAM_USER_ID, "is_bot": False, "first_name": "User", "username": username},
                        "text": f"/start@{BOT_USERNAME}" if chat_type != "private" else "/start",
                    },
                }
            )
        self.updates.put_nowait(updates)

    async def next_reply(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.replies.get(), timeout=10)

    async def handle(self, request: web.Request) -> web.Response:
        match request.path:
            case "/token":
                return web.json_response({"access_token": "service-token", "token_type": "Bearer", "expires_in": 60})
            case "/api/v1/users":
                return await self.register(request)

        prefix, _, method = request.path.rpartition("/")
        if prefix != f"/bot{TELEGRAM_TOKEN}":
            return web.Response(status=404)
        match method:
            case "getMe":
                return bot_identity()
            case "getUpdates":
                return web.json_response({"ok": True, "result": await self.updates.get()})
            case "sendMessage":
                return await self.reply(request)
            case _:
                return web.Response(status=404)

    async def register(self, request: web.Request) -> web.Response:
        assert request.method == "POST"
        assert request.headers.get("Authorization") == "Bearer service-token"
        body = await request.json()
        self.registrations.append(body)
        if not self.backend_available:
            return web.json_response({"detail": "Service unavailable"}, status=503)
        if self.registrations_in_parallel is not None:
            await self.registrations_in_parallel.wait()

        login = body["login"]
        status = 200 if login in self.users else 201
        user_id = self.users.setdefault(login, BACKEND_USER_ID + len(self.users))
        return web.json_response(
            {
                "id": user_id,
                "login": login,
                "display_name": None,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            },
            status=status,
        )

    async def reply(self, request: web.Request) -> web.Response:
        params = await request.json() if request.content_type == "application/json" else dict(await request.post())
        chat_id = int(params["chat_id"])
        await self.replies.put(params)
        return web.json_response(
            {
                "ok": True,
                "result": {
                    "message_id": 100,
                    "date": 1_767_225_600,
                    "chat": {"id": chat_id, "type": "supergroup" if chat_id < 0 else "private"},
                    "text": params["text"],
                },
            }
        )


@pytest.fixture
async def services() -> AsyncIterator[StartServices]:
    fakes = StartServices()
    async with serve_http(fakes.handle) as fakes.url:
        try:
            yield fakes
        finally:
            fakes.updates.put_nowait([])


@pytest.fixture
async def postgres(postgres_environment: dict[str, str]) -> AsyncIterator[AsyncConnection]:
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


@pytest.fixture
async def bot(services: StartServices, postgres_environment: dict[str, str]) -> AsyncIterator[None]:
    async with run_process(COMMAND, bot_environment(services.url) | postgres_environment):
        yield


async def saved_links(connection: AsyncConnection) -> list[tuple[int, int, int | None]]:
    cursor = await connection.execute("SELECT telegram_user_id, backend_user_id, private_chat_id FROM telegram_users")
    return await cursor.fetchall()


@pytest.mark.usefixtures("bot")
async def test_first_start_registers_the_user_and_repeated_start_reuses_the_saved_link(
    services: StartServices, postgres: AsyncConnection
) -> None:
    # arrange
    original_username = "original_username"

    # act
    services.send_start(username=original_username)
    first_reply = await services.next_reply()
    first_links = await saved_links(postgres)
    services.send_start(username="changed_username")
    second_reply = await services.next_reply()

    # assert
    assert first_reply["text"] == second_reply["text"] == MENU
    assert int(first_reply["chat_id"]) == int(second_reply["chat_id"]) == TELEGRAM_USER_ID
    assert services.registrations == [{"login": LOGIN}]
    assert first_links == await saved_links(postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_start_confirms_the_private_chat_for_an_existing_link(
    services: StartServices, postgres: AsyncConnection
) -> None:
    # arrange
    await postgres.execute(
        "INSERT INTO telegram_users (telegram_user_id, backend_user_id) VALUES (%s, %s)",
        (TELEGRAM_USER_ID, BACKEND_USER_ID),
    )

    # act
    services.send_start()
    reply = await services.next_reply()

    # assert
    assert reply["text"] == MENU
    assert not services.registrations
    assert await saved_links(postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_start_in_a_group_links_to_the_private_chat_without_registering(
    services: StartServices, postgres: AsyncConnection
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
    assert not await saved_links(postgres)


@pytest.mark.usefixtures("bot")
async def test_concurrent_start_commands_save_one_link_and_open_the_same_menu(
    services: StartServices, postgres: AsyncConnection
) -> None:
    # arrange
    services.registrations_in_parallel = asyncio.Barrier(2)

    # act
    services.send_start(count=2)
    replies = [await services.next_reply() for _ in range(2)]

    # assert
    assert [reply["text"] for reply in replies] == [MENU, MENU]
    assert services.registrations == [{"login": LOGIN}, {"login": LOGIN}]
    assert services.users == {LOGIN: BACKEND_USER_ID}
    assert await saved_links(postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_repeated_start_recovers_after_the_backend_registered_but_the_write_failed(
    services: StartServices, postgres: AsyncConnection
) -> None:
    # arrange
    await postgres.execute("ALTER TABLE telegram_users ADD CONSTRAINT reject_registration CHECK (false)")

    # act
    try:
        services.send_start()
        first_reply = await services.next_reply()
        links_after_failure = await saved_links(postgres)
    finally:
        await postgres.execute("ALTER TABLE telegram_users DROP CONSTRAINT reject_registration")
    services.send_start()
    second_reply = await services.next_reply()

    # assert
    assert first_reply["text"] == TRY_AGAIN
    assert not links_after_failure
    assert second_reply["text"] == MENU
    assert services.registrations == [{"login": LOGIN}, {"login": LOGIN}]
    assert services.users == {LOGIN: BACKEND_USER_ID}
    assert await saved_links(postgres) == [EXPECTED_LINK]


@pytest.mark.usefixtures("bot")
async def test_start_suggests_retrying_when_the_backend_is_unavailable(
    services: StartServices, postgres: AsyncConnection
) -> None:
    # arrange
    services.backend_available = False

    # act
    services.send_start()
    reply = await services.next_reply()

    # assert
    assert reply["text"] == TRY_AGAIN
    assert services.registrations == [{"login": LOGIN}]
    assert not await saved_links(postgres)


async def test_start_suggests_retrying_when_postgres_is_unavailable(services: StartServices) -> None:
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
