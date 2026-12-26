import asyncio
import json
from typing import Any
from uuid import UUID

from aiohttp import web

from tests.functional.bot_support import BOT_USERNAME, TELEGRAM_TOKEN, bot_identity

TELEGRAM_USER_ID = 4_503_599_627_370_495
BACKEND_USER_ID = 71
LOGIN = f"telegram:{TELEGRAM_USER_ID}"
DATE = 1_767_225_600
TIMESTAMP = "2026-01-01T00:00:00Z"


def button_data(reply: dict[str, Any], label: str) -> str:
    markup = reply["reply_markup"]
    if isinstance(markup, str):
        markup = json.loads(markup)
    return next(
        button["callback_data"] for row in markup["inline_keyboard"] for button in row if button["text"] == label
    )


class ChatServices:
    def __init__(self) -> None:
        self.url = ""
        self.updates: asyncio.Queue[list[dict[str, object]]] = asyncio.Queue()
        self.replies: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.callback_answers: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.registrations: list[dict[str, str]] = []
        self.users: dict[str, int] = {}
        self.registrations_in_parallel: asyncio.Barrier | None = None
        self.backend_available = True
        self.games: dict[str, dict[str, Any]] = {}
        self.participants: dict[str, list[int]] = {}
        self.game_requests: list[tuple[str, str, dict[str, str] | None]] = []
        self.lose_create_response = False
        self.reject_game_name = False
        self._update_id = 0
        self._bot_message_id = 100

    def send_start(
        self,
        *,
        username: str = "first_username",
        chat_id: int = TELEGRAM_USER_ID,
        chat_type: str = "private",
        user_id: int = TELEGRAM_USER_ID,
        count: int = 1,
    ) -> None:
        text = f"/start@{BOT_USERNAME}" if chat_type != "private" else "/start"
        updates = []
        for _ in range(count):
            update_id = self._next_update_id()
            message = self._user_message(update_id, text, chat_id, chat_type, user_id, username)
            updates.append({"update_id": update_id, "message": message})
        self.updates.put_nowait(updates)

    def send_text(
        self, text: str, *, reply_to: dict[str, Any] | None = None, user_id: int = TELEGRAM_USER_ID, deliveries: int = 1
    ) -> None:
        message = self._user_message(self._update_id + 1, text, user_id, "private", user_id, "user")
        if reply_to is not None:
            message["reply_to_message"] = self._bot_message(reply_to, user_id)
        self.updates.put_nowait([{"update_id": self._next_update_id(), "message": message} for _ in range(deliveries)])

    def click(
        self, reply: dict[str, Any], label: str, *, chat_id: int = TELEGRAM_USER_ID, user_id: int = TELEGRAM_USER_ID
    ) -> None:
        self.send_callback(reply, button_data(reply, label), chat_id=chat_id, user_id=user_id)

    def send_callback(
        self, reply: dict[str, Any], data: str, *, chat_id: int = TELEGRAM_USER_ID, user_id: int = TELEGRAM_USER_ID
    ) -> None:
        update_id = self._next_update_id()
        self.updates.put_nowait(
            [
                {
                    "update_id": update_id,
                    "callback_query": {
                        "id": str(update_id),
                        "from": {"id": user_id, "is_bot": False, "first_name": "User"},
                        "message": self._bot_message(reply, chat_id),
                        "chat_instance": str(chat_id),
                        "data": data,
                    },
                }
            ]
        )

    def _next_update_id(self) -> int:
        self._update_id += 1
        return self._update_id

    @staticmethod
    def _user_message(
        message_id: int, text: str, chat_id: int, chat_type: str, user_id: int, username: str
    ) -> dict[str, object]:
        return {
            "message_id": message_id,
            "date": DATE,
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": user_id, "is_bot": False, "first_name": "User", "username": username},
            "text": text,
        }

    @staticmethod
    def _bot_message(reply: dict[str, Any], chat_id: int) -> dict[str, object]:
        return {
            "message_id": reply["message_id"],
            "date": DATE,
            "chat": {"id": chat_id, "type": "supergroup" if chat_id < 0 else "private"},
            "from": {"id": 123456, "is_bot": True, "first_name": "Test", "username": BOT_USERNAME},
            "text": reply["text"],
        }

    async def next_reply(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.replies.get(), timeout=10)

    async def next_callback_answer(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.callback_answers.get(), timeout=10)

    async def handle(self, request: web.Request) -> web.Response:
        match request.path:
            case "/token":
                return web.json_response({"access_token": "service-token", "token_type": "Bearer", "expires_in": 60})
            case "/api/v1/users":
                return await self.register(request)

        if request.path.startswith("/api/v1/users/"):
            return await self.handle_games(request)

        prefix, _, method = request.path.rpartition("/")
        if prefix != f"/bot{TELEGRAM_TOKEN}":
            return web.Response(status=404)
        match method:
            case "getMe":
                return bot_identity()
            case "getUpdates":
                return web.json_response({"ok": True, "result": await self.updates.get()})
            case "sendMessage":
                params = await self._telegram_params(request)
                self._bot_message_id += 1
                params["message_id"] = self._bot_message_id
                await self.replies.put(params)
                return web.json_response({"ok": True, "result": self._bot_message(params, int(params["chat_id"]))})
            case "answerCallbackQuery":
                await self.callback_answers.put(await self._telegram_params(request))
                return web.json_response({"ok": True, "result": True})
            case _:
                return web.Response(status=404)

    @staticmethod
    async def _telegram_params(request: web.Request) -> dict[str, Any]:
        return await request.json() if request.content_type == "application/json" else dict(await request.post())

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
            {"id": user_id, "login": login, "display_name": None, "created_at": TIMESTAMP, "updated_at": TIMESTAMP},
            status=status,
        )

    def add_game(self, organizer_id: int, name: str) -> str:
        game_id = str(UUID(int=len(self.games) + 1))
        self.games[game_id] = {
            "id": game_id,
            "organizer_user_id": organizer_id,
            "name": name,
            "description": None,
            "state": "registration_open",
            "starts_at": None,
            "ends_at": None,
            "created_at": TIMESTAMP,
            "updated_at": TIMESTAMP,
        }
        return game_id

    async def handle_games(self, request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer service-token"
        organizer_id, scope, *tail = request.path.removeprefix("/api/v1/users/").split("/")
        assert scope == "games"
        body = await request.json() if request.method == "POST" else None
        self.game_requests.append((request.method, request.path, body))
        own_games = [game for game in self.games.values() if game["organizer_user_id"] == int(organizer_id)]
        if body is not None:
            assert not tail
            if self.reject_game_name:
                return web.json_response({"detail": []}, status=422)
            game_id = self.add_game(int(organizer_id), body["name"])
            if self.lose_create_response:
                assert request.transport is not None
                request.transport.close()
            return web.json_response(self.games[game_id], status=201)
        if not tail:
            return web.json_response(own_games)
        for game in own_games:
            if tail == [game["id"]]:
                return web.json_response(game)
            if tail == [game["id"], "participants"]:
                return web.json_response([{"user_id": user_id} for user_id in self.participants.get(game["id"], [])])
        return web.json_response({"detail": "Game or organizer not found"}, status=404)
