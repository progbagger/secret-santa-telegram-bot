import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from aiohttp import web

from tests.functional.bot_support import BOT_USERNAME, TELEGRAM_TOKEN, bot_identity

TELEGRAM_USER_ID = 4_503_599_627_370_495
BACKEND_USER_ID = 71
LOGIN = f"telegram:{TELEGRAM_USER_ID}"
DATE = 1_767_225_600
TIMESTAMP = "2026-01-01T00:00:00Z"


def reply_markup(reply: dict[str, Any]) -> dict[str, Any]:
    markup = reply["reply_markup"]
    return json.loads(markup) if isinstance(markup, str) else markup


def button_data(reply: dict[str, Any], label: str) -> str:
    markup = reply_markup(reply)
    return next(
        button["callback_data"] for row in markup["inline_keyboard"] for button in row if button["text"] == label
    )


def assert_main_menu_keyboard(reply: dict[str, Any]) -> None:
    markup = reply_markup(reply)
    assert markup["is_persistent"] in (True, "true")
    assert markup["keyboard"] == [[{"text": "Главное меню"}]]


@dataclass(slots=True)
class StoredInvitation:
    id: str
    game_id: str
    login: str
    state: str = "pending"

    def response(self) -> web.Response:
        return web.json_response({"id": self.id, "game_id": self.game_id, "state": self.state})


class ChatServices:
    def __init__(self) -> None:
        self.url = ""
        self.updates: asyncio.Queue[list[dict[str, object]]] = asyncio.Queue()
        self.replies: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.callback_answers: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.messages: dict[tuple[int, int], dict[str, Any]] = {}
        self.telegram_writes: list[tuple[str, int, int]] = []
        self.unmodified_edits: asyncio.Queue[int] = asyncio.Queue()
        self.registrations: list[dict[str, str]] = []
        self.users: dict[str, int] = {}
        self.registrations_in_parallel: asyncio.Barrier | None = None
        self.backend_available = True
        self.games: dict[str, dict[str, Any]] = {}
        self.participants: dict[str, list[int]] = {}
        self.game_requests: list[tuple[str, str, dict[str, str] | None]] = []
        self.lose_create_response = False
        self.reject_game_name = False
        self.game_draws: dict[str, list[tuple[int, int]]] = {}
        self.draw_result_unavailable = False
        self.draw_result_overrides: dict[tuple[str, int], dict[str, str | int]] = {}
        self.game_change_gate: asyncio.Event | None = None
        self.game_change_started = asyncio.Event()
        self.lose_game_change_response = False
        self.fail_game_refresh = False
        self.game_card_unavailable = False
        self.participation_requests: list[tuple[str, str]] = []
        self.lose_leave_response = False
        self.reject_leave_request = False
        self.invitations: dict[str, StoredInvitation] = {}
        self.invitation_requests: list[tuple[str, str, dict[str, str] | None]] = []
        self.lose_invitation_create_response = False
        self.reject_invitation_logins: set[str] = set()
        self.invitation_answer_gate: asyncio.Event | None = None
        self.invitation_answer_started = asyncio.Event()
        self.blocked_chats: set[int] = set()
        self.failed_deliveries: list[int] = []
        self.telegram_profiles: dict[int, dict[str, Any]] = {}
        self.profile_reads: list[int] = []
        self.reject_protected_message: asyncio.Event | None = None
        self._update_id = 0
        self._message_id = 100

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
            message = self._user_message(text, chat_id, chat_type, user_id, username)
            updates.append({"update_id": update_id, "message": message})
        self.updates.put_nowait(updates)

    def send_text(
        self, text: str, *, reply_to: dict[str, Any] | None = None, user_id: int = TELEGRAM_USER_ID, deliveries: int = 1
    ) -> None:
        message = self._user_message(text, user_id, "private", user_id, "user")
        if reply_to is not None:
            message["reply_to_message"] = self._bot_message(reply_to, user_id)
        self.updates.put_nowait([{"update_id": self._next_update_id(), "message": message} for _ in range(deliveries)])

    def share_users(
        self,
        request_id: int,
        *recipient_ids: int,
        user_id: int = TELEGRAM_USER_ID,
        chat_type: str = "private",
        deliveries: int = 1,
    ) -> None:
        chat_id = user_id if chat_type == "private" else -100
        message = self._user_message("", chat_id, chat_type, user_id, "user")
        message.pop("text")
        message["users_shared"] = {
            "request_id": request_id,
            "users": [{"user_id": recipient_id} for recipient_id in recipient_ids],
        }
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

    def _user_message(self, text: str, chat_id: int, chat_type: str, user_id: int, username: str) -> dict[str, object]:
        self._message_id += 1
        return {
            "message_id": self._message_id,
            "date": DATE,
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": user_id, "is_bot": False, "first_name": "User", "username": username},
            "text": text,
        }

    @staticmethod
    def _bot_message(reply: dict[str, Any], chat_id: int) -> dict[str, object]:
        message = {
            "message_id": reply["message_id"],
            "date": DATE,
            "chat": {"id": chat_id, "type": "supergroup" if chat_id < 0 else "private"},
            "from": {"id": 123456, "is_bot": True, "first_name": "Test", "username": BOT_USERNAME},
            "text": reply["text"],
        }
        if "reply_markup" in reply and "inline_keyboard" in (markup := reply_markup(reply)):
            message["reply_markup"] = markup
        return message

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

        if request.path.startswith("/api/v1/users/") and "invitations" in request.path.split("/"):
            return await self.handle_invitations(request)
        if request.path.startswith("/api/v1/users/") and "participations" in request.path.split("/"):
            return self.handle_participations(request)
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
            case "getChat":
                params = await self._telegram_params(request)
                return self.get_chat(int(params["chat_id"]))
            case "sendMessage":
                params = await self._telegram_params(request)
                if self.reject_protected_message is not None and params.get("protect_content") in (True, "true"):
                    self.reject_protected_message.set()
                    return web.json_response(
                        {"ok": False, "error_code": 400, "description": f"Rejected: {params['text']}"},
                        status=400,
                    )
                chat_id = int(params["chat_id"])
                if chat_id in self.blocked_chats:
                    self.failed_deliveries.append(chat_id)
                    return web.json_response(
                        {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"},
                        status=403,
                    )
                self._message_id += 1
                params["message_id"] = self._message_id
                self.messages[(chat_id, self._message_id)] = params
                self.telegram_writes.append((method, chat_id, self._message_id))
                await self.replies.put(params)
                return web.json_response({"ok": True, "result": self._bot_message(params, chat_id)})
            case "editMessageText" | "editMessageReplyMarkup":
                return await self.edit_message(method, await self._telegram_params(request))
            case "answerCallbackQuery":
                await self.callback_answers.put(await self._telegram_params(request))
                return web.json_response({"ok": True, "result": True})
            case _:
                return web.Response(status=404)

    @staticmethod
    async def _telegram_params(request: web.Request) -> dict[str, Any]:
        return await request.json() if request.content_type == "application/json" else dict(await request.post())

    async def edit_message(self, method: str, params: dict[str, Any]) -> web.Response:
        chat_id, message_id = int(params["chat_id"]), int(params["message_id"])
        self.telegram_writes.append((method, chat_id, message_id))
        old = self.messages.get((chat_id, message_id))
        if old is None:
            return web.json_response(
                {"ok": False, "error_code": 400, "description": "Bad Request: message to edit not found"}, status=400
            )

        updated = old | params | {"message_id": message_id}
        if "reply_markup" not in params:
            updated.pop("reply_markup", None)
        if updated == old:
            self.unmodified_edits.put_nowait(message_id)
            return web.json_response(
                {"ok": False, "error_code": 400, "description": "Bad Request: message is not modified"}, status=400
            )
        self.messages[(chat_id, message_id)] = updated
        if method == "editMessageText":
            await self.replies.put(updated)
        return web.json_response({"ok": True, "result": self._bot_message(updated, chat_id)})

    def get_chat(self, chat_id: int) -> web.Response:
        self.profile_reads.append(chat_id)
        profile = self.telegram_profiles.get(chat_id)
        if profile is None:
            return web.json_response(
                {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}, status=400
            )
        return web.json_response(
            {
                "ok": True,
                "result": {
                    "id": chat_id,
                    "type": "private",
                    "accent_color_id": 0,
                    "max_reaction_count": 1,
                    "accepted_gift_types": {
                        "unlimited_gifts": False,
                        "limited_gifts": False,
                        "unique_gifts": False,
                        "premium_subscription": False,
                        "gifts_from_channels": False,
                    },
                    **profile,
                },
            }
        )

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

    def set_game_state(self, game_id: str, state: str) -> None:
        game = self.games[game_id]
        if game["state"] != state:
            game["state"] = state
            updated_at = datetime.fromisoformat(game["updated_at"]) + timedelta(microseconds=1)
            game["updated_at"] = updated_at.isoformat()

    async def handle_games(self, request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer service-token"
        actor_id, scope, *tail = request.path.removeprefix("/api/v1/users/").split("/")
        assert scope == "games"
        body = await request.json() if request.can_read_body else None
        self.game_requests.append((request.method, request.path, body))
        if len(tail) == 2 and tail[1] == "draw-result":
            assert request.method == "GET" and body is None
            return self.get_draw_result(int(actor_id), tail[0])

        own_games = [game for game in self.games.values() if game["organizer_user_id"] == int(actor_id)]
        if request.method == "POST" and not tail:
            assert body is not None
            if self.reject_game_name:
                return web.json_response({"detail": []}, status=422)
            game_id = self.add_game(int(actor_id), body["name"])
            if self.lose_create_response:
                assert request.transport is not None
                request.transport.close()
            return web.json_response(self.games[game_id], status=201)
        if not tail:
            return web.json_response(own_games)
        for game in own_games:
            if tail == [game["id"]]:
                if self.game_card_unavailable:
                    return web.json_response({"detail": "Service unavailable"}, status=503)
                return web.json_response(game)
            if tail == [game["id"], "participants"]:
                return web.json_response([{"user_id": user_id} for user_id in self.participants.get(game["id"], [])])
            if tail[0] == game["id"] and request.method in {"POST", "PUT"}:
                assert body is None
                return await self.change_game(request, game["id"], tail[1:])
        return web.json_response({"detail": "Game or organizer not found"}, status=404)

    def get_draw_result(self, user_id: int, game_id: str) -> web.Response:
        game = self.games.get(game_id)
        if game is None or user_id not in self.participants.get(game_id, ()) or user_id not in self.users.values():
            return web.json_response({"detail": "Game or participant not found"}, status=404)
        if game["state"] != "drawn":
            return web.json_response({"detail": "Game draw has not been completed", "state": game["state"]}, status=409)
        if self.draw_result_unavailable:
            return web.json_response({"detail": "Game draw result could not be read"}, status=500)

        recipient_id = next(recipient for giver, recipient in self.game_draws[game_id] if giver == user_id)
        login = next(login for login, existing_id in self.users.items() if existing_id == recipient_id)
        payload = {"recipient_user_id": recipient_id, "recipient_login": login}
        payload.update(self.draw_result_overrides.get((game_id, user_id), {}))
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    def handle_participations(self, request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer service-token"
        assert not request.can_read_body
        actor_id, scope, *tail = request.path.removeprefix("/api/v1/users/").split("/")
        assert scope == "participations"
        self.participation_requests.append((request.method, request.path))
        user_id = int(actor_id)
        if request.method == "GET":
            assert not tail
            if user_id not in self.users.values():
                return web.json_response({"detail": "User not found"}, status=404)
            cards = [
                {"game_id": game_id, "game_name": game["name"], "state": game["state"]}
                for game_id, game in self.games.items()
                if user_id in self.participants.get(game_id, [])
            ]
            return web.json_response(cards)

        assert request.method == "DELETE"
        (game_id,) = tail
        game = self.games.get(game_id)
        members = self.participants.get(game_id, [])
        if game is None or user_id not in members:
            return web.json_response({"detail": "Game or participant not found"}, status=404)
        if game["state"] == "drawn":
            return web.json_response({"detail": "Game state does not allow this operation"}, status=409)
        if self.reject_leave_request:
            return web.json_response({"detail": "Service unavailable"}, status=503)
        members.remove(user_id)
        if self.lose_leave_response:
            assert request.transport is not None
            request.transport.close()
        return web.Response(status=204)

    async def change_game(self, request: web.Request, game_id: str, action: list[str]) -> web.Response:
        self.game_change_started.set()
        if self.game_change_gate is not None:
            await self.game_change_gate.wait()

        game = self.games[game_id]
        state = game["state"]
        conflict = {"detail": "Game state does not allow this operation"}
        if action[0] == "participants":
            assert request.method == "PUT"
            if state != "registration_open":
                return web.json_response(conflict, status=409)
            user_id = int(action[1])
            if user_id not in self.users.values():
                return web.json_response({"detail": "User not found"}, status=404)
            members = self.participants.setdefault(game_id, [])
            if user_id not in members:
                members.append(user_id)
            response = web.Response(status=204)
        else:
            assert request.method == "POST"
            if action == ["draw"]:
                if state == "registration_open":
                    return web.json_response(conflict, status=409)
                if state == "registration_closed":
                    members = self.participants.get(game_id, [])
                    if len(members) < 2:
                        return web.json_response({"detail": "At least two participants are required"}, status=409)
                    self.game_draws[game_id] = list(zip(members, members[1:] + members[:1], strict=True))
                    self.set_game_state(game_id, "drawn")
            else:
                assert action in (["registration", "close"], ["registration", "reopen"])
                if state == "drawn":
                    return web.json_response(conflict, status=409)
                target = "registration_closed" if action[1] == "close" else "registration_open"
                self.set_game_state(game_id, target)
            response = web.json_response(game)

        if self.lose_game_change_response:
            assert request.transport is not None
            request.transport.close()
        self.game_card_unavailable = self.fail_game_refresh
        return response

    async def handle_invitations(self, request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer service-token"
        actor_id, scope, *tail = request.path.removeprefix("/api/v1/users/").split("/")
        body = await request.json() if request.can_read_body else None
        self.invitation_requests.append((request.method, request.path, body))
        if scope == "games":
            assert request.method == "POST" and body is not None
            game_id, resource = tail
            assert resource == "invitations"
            return self.create_invitation(request, int(actor_id), game_id, body["login"])

        assert scope == "invitations"
        login = next((login for login, user_id in self.users.items() if user_id == int(actor_id)), None)
        if login is None:
            return web.json_response({"detail": "User not found"}, status=404)
        if not tail:
            assert request.method == "GET"
            return web.json_response(
                [
                    {"id": invitation.id, "game_id": invitation.game_id, "game_name": game["name"]}
                    for invitation in self.invitations.values()
                    if invitation.login == login
                    and invitation.state == "pending"
                    and (game := self.games.get(invitation.game_id)) is not None
                    and game["state"] == "registration_open"
                ]
            )

        assert request.method == "POST" and body is None
        invitation_id, operation = tail
        invitation = self.invitations.get(invitation_id)
        if invitation is None or invitation.login != login or invitation.game_id not in self.games:
            return web.json_response({"detail": "Invitation not found"}, status=404)
        self.invitation_answer_started.set()
        if self.invitation_answer_gate is not None:
            await self.invitation_answer_gate.wait()
        return self.answer_invitation(invitation, int(actor_id), operation)

    def create_invitation(self, request: web.Request, organizer_id: int, game_id: str, login: str) -> web.Response:
        game = self.games.get(game_id)
        if game is None or game["organizer_user_id"] != organizer_id:
            return web.json_response({"detail": "Game or organizer not found"}, status=404)
        for invitation in self.invitations.values():
            if (invitation.game_id, invitation.login, invitation.state) == (game_id, login, "pending"):
                return invitation.response()
        if game["state"] != "registration_open":
            return web.json_response({"detail": "Game state does not allow this operation"}, status=409)
        if login in self.reject_invitation_logins:
            return web.json_response({"detail": "Service unavailable"}, status=503)

        invitation_id = str(UUID(int=len(self.invitations) + 1))
        invitation = StoredInvitation(invitation_id, game_id, login)
        self.invitations[invitation_id] = invitation
        if self.lose_invitation_create_response:
            assert request.transport is not None
            request.transport.close()
        response = invitation.response()
        response.set_status(201)
        return response

    def answer_invitation(self, invitation: StoredInvitation, user_id: int, operation: str) -> web.Response:
        desired = {"accept": "accepted", "decline": "declined"}[operation]
        if invitation.state == desired:
            return invitation.response()
        if invitation.state != "pending":
            return web.json_response({"detail": "Invitation state does not allow this operation"}, status=409)
        if desired == "accepted":
            if self.games[invitation.game_id]["state"] != "registration_open":
                return web.json_response({"detail": "Game state does not allow this operation"}, status=409)
            members = self.participants.setdefault(invitation.game_id, [])
            if user_id not in members:
                members.append(user_id)
        invitation.state = desired
        return invitation.response()


async def open_menu(
    services: ChatServices, *, user_id: int = TELEGRAM_USER_ID, username: str = "first_username"
) -> dict[str, Any]:
    services.send_start(user_id=user_id, chat_id=user_id, username=username)
    assert_main_menu_keyboard(await services.next_reply())
    return await services.next_reply()


async def click_and_read(
    services: ChatServices, message: dict[str, Any], label: str, *, user_id: int = TELEGRAM_USER_ID
) -> dict[str, Any]:
    services.click(message, label, chat_id=user_id, user_id=user_id)
    await services.next_callback_answer()
    return await services.next_reply()
