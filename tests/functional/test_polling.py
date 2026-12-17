import asyncio
import signal
import sys

import pytest
from aiohttp import web
from hamcrest import assert_that, contains_string

from tests.functional.http_support import run_process, serve_http

COMMAND = [sys.executable, "-m", "secret_santa_telegram_bot"]
TELEGRAM_TOKEN = "123456:example-token-for-local-tests"
CLIENT_SECRET = "example-client-secret-for-local-tests"
PRIVATE_TEXT = "private Telegram content marker"


class TelegramFake:
    def __init__(self, *, malformed_once: bool = False) -> None:
        self.malformed_once = malformed_once
        self.update_sent = False
        self.update_acknowledged = asyncio.Event()
        self.release_poll = asyncio.Event()
        self.methods: list[str] = []
        self.offsets: list[object] = []

    async def handle(self, request: web.Request) -> web.Response:
        method = request.path.rsplit("/", 1)[-1]
        self.methods.append(method)
        if method == "getMe":
            return web.json_response(
                {
                    "ok": True,
                    "result": {
                        "id": 123456,
                        "is_bot": True,
                        "first_name": "Test",
                        "username": "secret_santa_test_bot",
                        "can_join_groups": True,
                        "can_read_all_group_messages": False,
                        "supports_guest_queries": False,
                        "supports_inline_queries": False,
                        "needs_inline_query_location": False,
                        "can_connect_to_business": False,
                        "has_main_web_app": False,
                        "has_topics_enabled": False,
                        "allows_users_to_create_topics": False,
                        "has_topic_sidebar": False,
                        "can_manage_bots": False,
                        "supports_join_request_queries": False,
                    },
                }
            )
        if method != "getUpdates":
            return web.Response(status=404)

        if self.malformed_once:
            self.malformed_once = False
            return web.Response(text=PRIVATE_TEXT)

        if not self.update_sent:
            self.update_sent = True
            update = {
                "update_id": 40,
                "message": {
                    "message_id": 1,
                    "date": 1_767_225_600,
                    "chat": {"id": 12, "type": "private"},
                    "from": {"id": 12, "is_bot": False, "first_name": "User"},
                    "text": PRIVATE_TEXT,
                },
            }
            return web.json_response({"ok": True, "result": [update]})

        params = await request.json() if request.content_type == "application/json" else await request.post()
        offset = params.get("offset")
        self.offsets.append(offset)
        if offset in (41, "41"):
            self.update_acknowledged.set()
        await self.release_poll.wait()
        return web.json_response({"ok": True, "result": []})


def environment(fake_url: str) -> dict[str, str]:
    return {
        "TELEGRAM_BOT_TOKEN": TELEGRAM_TOKEN,
        "TELEGRAM_API_BASE_URL": fake_url,
        "TOKEN_BOT_CLIENT_SECRET": CLIENT_SECRET,
        "BACKEND_API_BASE_URL": fake_url,
        "TOKEN_ISSUER_URL": fake_url,
        "PYTHONWARNINGS": "default",
    }


async def poll_and_stop(telegram: TelegramFake) -> tuple[int | None, str]:
    async with serve_http(telegram.handle) as fake_url:
        try:
            async with run_process(COMMAND, environment(fake_url)) as process:
                try:
                    await asyncio.wait_for(telegram.update_acknowledged.wait(), timeout=10)
                except TimeoutError:
                    if process.returncode is None:
                        process.kill()
                    output, _ = await process.communicate()
                    pytest.fail(
                        f"Polling did not acknowledge the update: {telegram.methods}, {telegram.offsets}\n"
                        f"{output.decode()}"
                    )
                process.send_signal(signal.SIGTERM)
                output, _ = await asyncio.wait_for(process.communicate(), timeout=5)
        finally:
            telegram.release_poll.set()
    return process.returncode, output.decode()


async def test_polling_receives_updates_and_shuts_down_on_sigterm() -> None:
    # arrange
    telegram = TelegramFake()

    # act
    returncode, output = await poll_and_stop(telegram)

    # assert
    assert returncode == 0
    assert telegram.methods == ["getMe", "getUpdates", "getUpdates"]
    assert_that(output, contains_string("Polling stopped"))
    assert "Unclosed" not in output
    assert TELEGRAM_TOKEN not in output
    assert CLIENT_SECRET not in output
    assert PRIVATE_TEXT not in output


async def test_recovers_from_a_malformed_telegram_response_without_logging_it() -> None:
    # arrange
    telegram = TelegramFake(malformed_once=True)

    # act
    returncode, output = await poll_and_stop(telegram)

    # assert
    assert returncode == 0
    assert_that(output, contains_string("Некорректный ответ Telegram Bot API"))
    assert PRIVATE_TEXT not in output


@pytest.mark.parametrize(
    ("name", "value"),
    [("TELEGRAM_BOT_TOKEN", ""), ("TOKEN_ISSUER_URL", f"http://user:{CLIENT_SECRET}@127.0.0.1")],
)
async def test_rejects_missing_or_invalid_configuration_without_printing_values(name: str, value: str) -> None:
    # arrange
    config = environment("http://127.0.0.1:1") | {name: value}

    # act
    async with run_process(COMMAND, config) as process:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=5)

    # assert
    assert process.returncode == 2
    assert_that(output.decode(), contains_string(name))
    assert CLIENT_SECRET.encode() not in output
    assert TELEGRAM_TOKEN.encode() not in output
