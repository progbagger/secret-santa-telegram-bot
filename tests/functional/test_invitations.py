import asyncio
from typing import Any
from uuid import uuid4

import pytest

from tests.functional.bot_support import BOT_USERNAME
from tests.functional.chat_support import (
    BACKEND_USER_ID,
    TELEGRAM_USER_ID,
    ChatServices,
    StoredInvitation,
    button_data,
    reply_markup,
)

pytestmark = pytest.mark.usefixtures("bot", "bot_postgres")
RECIPIENT_ID = TELEGRAM_USER_ID - 1
RECIPIENT_LOGIN = f"telegram:{RECIPIENT_ID}"
RECIPIENT_PATH = f"/api/v1/users/{BACKEND_USER_ID + 1}/invitations"


async def _start(services: ChatServices, user_id: int = TELEGRAM_USER_ID) -> dict[str, Any]:
    services.send_start(user_id=user_id, chat_id=user_id)
    return await services.next_reply()


async def _click(
    services: ChatServices, message: dict[str, Any], label: str, user_id: int = TELEGRAM_USER_ID
) -> dict[str, Any]:
    services.click(message, label, user_id=user_id, chat_id=user_id)
    await services.next_callback_answer()
    return await services.next_reply()


async def _open_game(services: ChatServices, name: str = "Новый год") -> tuple[str, dict[str, Any]]:
    menu = await _start(services)
    game_id = services.add_game(BACKEND_USER_ID, name)
    listing = await _click(services, menu, "Мои игры")
    return game_id, await _click(services, listing, name)


def _selector(prompt: dict[str, Any]) -> dict[str, Any]:
    button = reply_markup(prompt)["keyboard"][0][0]
    return button["request_users"]


async def _deliver_invitation(services: ChatServices) -> tuple[str, dict[str, Any], dict[str, Any]]:
    game_id, game_card = await _open_game(services)
    recipient_menu = await _start(services, RECIPIENT_ID)
    prompt = await _click(services, game_card, "Пригласить")
    services.share_user(_selector(prompt)["request_id"], RECIPIENT_ID)
    delivered = await services.next_reply()
    assert (await services.next_reply())["text"] == "Приглашение отправлено."
    return game_id, recipient_menu, delivered


@pytest.mark.parametrize(
    ("action", "state", "operation", "feedback", "opposite"),
    [
        ("Вступить", "accepted", "accept", "Ты вступил в игру.", "Отказаться"),
        ("Отказаться", "declined", "decline", "Приглашение отклонено.", "Вступить"),
    ],
)
async def test_recipient_can_repeat_the_same_response_but_cannot_change_it(
    services: ChatServices, action: str, state: str, operation: str, feedback: str, opposite: str
) -> None:
    # arrange
    game_id, menu, delivered = await _deliver_invitation(services)
    pending = await _click(services, menu, "Приглашения", RECIPIENT_ID)
    (invitation,) = services.invitations.values()

    # act
    first = await _click(services, delivered, action, RECIPIENT_ID)
    services.click(delivered, action, user_id=RECIPIENT_ID, chat_id=RECIPIENT_ID)
    await services.next_callback_answer()
    repeated = await asyncio.wait_for(services.unmodified_edits.get(), timeout=10)
    services.click(delivered, opposite, user_id=RECIPIENT_ID, chat_id=RECIPIENT_ID)
    changed = await services.next_callback_answer()
    pending_after = await _click(services, first, "Назад", RECIPIENT_ID)

    # assert
    assert int(delivered["chat_id"]) == RECIPIENT_ID
    assert delivered["text"] == "Приглашение в игру «Новый год»."
    assert button_data(pending, "Новый год")
    assert first["text"].endswith(feedback)
    assert first["message_id"] == repeated == pending_after["message_id"] == delivered["message_id"]
    assert "Изменить ответ нельзя" in changed["text"]
    assert pending_after["text"] == "У тебя нет ожидающих приглашений."
    assert invitation.login == RECIPIENT_LOGIN
    assert invitation.state == state
    assert services.participants.get(game_id, []) == ([BACKEND_USER_ID + 1] if state == "accepted" else [])
    if state == "accepted":
        assert button_data(first, "Кому я дарю?")
    assert services.invitation_requests[:3] == [
        (
            "POST",
            f"/api/v1/users/{BACKEND_USER_ID}/games/{game_id}/invitations",
            {"login": RECIPIENT_LOGIN},
        ),
        ("GET", RECIPIENT_PATH, None),
        ("POST", f"{RECIPIENT_PATH}/{invitation.id}/{operation}", None),
    ]


@pytest.mark.parametrize("recipient_started", [False, True], ids=["unregistered", "blocked-bot"])
async def test_undelivered_invitation_is_available_from_the_private_inbox(
    services: ChatServices, recipient_started: bool
) -> None:
    # arrange
    game_id, game_card = await _open_game(services)
    if recipient_started:
        await _start(services, RECIPIENT_ID)
        services.blocked_chats.add(RECIPIENT_ID)
    prompt = await _click(services, game_card, "Пригласить")
    selection = _selector(prompt)

    # act
    services.share_user(selection["request_id"], RECIPIENT_ID)
    organizer_reply = await services.next_reply()
    registered_before_delivery = RECIPIENT_LOGIN in services.users
    services.blocked_chats.discard(RECIPIENT_ID)
    menu = await _start(services, RECIPIENT_ID)
    inbox = await _click(services, menu, "Приглашения", RECIPIENT_ID)
    card = await _click(services, inbox, "Новый год", RECIPIENT_ID)
    joined = await _click(services, card, "Вступить", RECIPIENT_ID)

    # assert
    assert selection["user_is_bot"] is False
    assert selection["max_quantity"] == 1
    assert registered_before_delivery == recipient_started
    assert services.failed_deliveries == ([RECIPIENT_ID] if recipient_started else [])
    assert int(organizer_reply["chat_id"]) == TELEGRAM_USER_ID
    assert "Приглашение создано" in organizer_reply["text"]
    assert f"https://t.me/{BOT_USERNAME}?start=register" in organizer_reply["text"]
    assert reply_markup(organizer_reply)["remove_keyboard"]
    assert card["text"] == "Приглашение в игру «Новый год»."
    assert joined["text"].endswith("Ты вступил в игру.")
    assert inbox["message_id"] == card["message_id"] == joined["message_id"] == menu["message_id"]
    assert services.participants[game_id] == [BACKEND_USER_ID + 1]


@pytest.mark.parametrize("reset", ["/start", "/cancel"])
async def test_only_the_current_selection_from_its_organizer_creates_an_invitation(
    services: ChatServices, reset: str
) -> None:
    # arrange
    _, game_card = await _open_game(services)
    first = _selector(await _click(services, game_card, "Пригласить"))
    other_user = RECIPIENT_ID - 1
    await _start(services, other_user)

    # act
    services.send_text(reset)
    cleared = await services.next_reply()
    await services.next_reply()
    current = _selector(await _click(services, game_card, "Пригласить"))
    services.share_user(first["request_id"], RECIPIENT_ID)
    stale = await services.next_reply()
    services.share_user(current["request_id"], RECIPIENT_ID, user_id=other_user)
    wrong_user = await services.next_reply()
    services.share_user(current["request_id"], RECIPIENT_ID, deliveries=2)
    outcomes = [await services.next_reply(), await services.next_reply()]

    # assert
    assert reply_markup(cleared)["remove_keyboard"]
    assert first["request_id"] != current["request_id"]
    assert "запрос выбора уже закрыт" in stale["text"]
    assert "запрос выбора уже закрыт" in wrong_user["text"]
    assert "reply_markup" not in stale
    assert sum("Приглашение создано" in reply["text"] for reply in outcomes) == 1
    assert sum("запрос выбора уже закрыт" in reply["text"] for reply in outcomes) == 1
    assert len(services.invitation_requests) == 1
    assert len(services.invitations) == 1


async def test_lost_create_response_is_not_reported_as_success_or_retried(services: ChatServices) -> None:
    # arrange
    _, game_card = await _open_game(services)
    services.lose_invitation_create_response = True
    prompt = await _click(services, game_card, "Пригласить")

    # act
    services.share_user(_selector(prompt)["request_id"], RECIPIENT_ID)
    feedback = await services.next_reply()
    menu = await _start(services, RECIPIENT_ID)
    inbox = await _click(services, menu, "Приглашения", RECIPIENT_ID)

    # assert
    assert feedback["text"] == "Не удалось подтвердить создание приглашения."
    assert button_data(inbox, "Новый год")
    assert [method for method, _, _ in services.invitation_requests] == ["POST", "GET"]


async def test_game_closed_after_opening_the_selector_cannot_get_a_new_invitation(services: ChatServices) -> None:
    # arrange
    game_id, game_card = await _open_game(services)
    prompt = await _click(services, game_card, "Пригласить")
    services.games[game_id]["state"] = "registration_closed"

    # act
    services.share_user(_selector(prompt)["request_id"], RECIPIENT_ID)
    rejected = await services.next_reply()
    stale_button = await _click(services, game_card, "Пригласить")

    # assert
    assert "Сейчас нельзя пригласить участника" in rejected["text"]
    assert "Набор закрыт" in stale_button["text"]
    assert not services.invitations
    assert len(services.invitation_requests) == 1


async def test_foreign_and_group_buttons_cannot_accept_an_invitation(services: ChatServices) -> None:
    # arrange
    game_id, _, delivered = await _deliver_invitation(services)
    outsider_id = RECIPIENT_ID - 1
    outsider = await _start(services, outsider_id)
    before_group = services.invitation_requests[:]

    # act
    services.click(delivered, "Вступить", chat_id=-100, user_id=RECIPIENT_ID)
    group = await services.next_callback_answer()
    after_group = services.invitation_requests[:]
    foreign_inbox = await _click(services, outsider, "Приглашения", outsider_id)
    services.send_callback(foreign_inbox, button_data(delivered, "Вступить"), chat_id=outsider_id, user_id=outsider_id)
    foreign_card = await services.next_callback_answer()

    # assert
    assert group["text"] == "Открой личный чат с ботом и отправь /start."
    assert before_group == after_group
    assert foreign_inbox["text"] == "У тебя нет ожидающих приглашений."
    assert foreign_card["text"] == "Приглашение недоступно."
    assert services.invitation_requests[-1][1].startswith(f"/api/v1/users/{BACKEND_USER_ID + 2}/")
    assert next(iter(services.invitations.values())).state == "pending"
    assert not services.participants.get(game_id)


async def test_closing_registration_during_accept_hides_invitation_until_reopening(services: ChatServices) -> None:
    # arrange
    game_id, menu, delivered = await _deliver_invitation(services)
    gate = services.invitation_answer_gate = asyncio.Event()

    # act
    services.click(delivered, "Вступить", chat_id=RECIPIENT_ID, user_id=RECIPIENT_ID)
    try:
        await asyncio.wait_for(services.invitation_answer_started.wait(), timeout=10)
        services.games[game_id]["state"] = "registration_closed"
    finally:
        gate.set()
    too_late = await services.next_callback_answer()
    hidden = await _click(services, menu, "Приглашения", RECIPIENT_ID)
    members_while_closed = services.participants.get(game_id, [])[:]
    services.games[game_id]["state"] = "registration_open"
    menu = await _click(services, hidden, "Назад", RECIPIENT_ID)
    visible_again = await _click(services, menu, "Приглашения", RECIPIENT_ID)
    accepted = await _click(services, delivered, "Вступить", RECIPIENT_ID)

    # assert
    assert too_late["text"] == "Набор закрыт. Сейчас вступить в игру нельзя."
    assert hidden["text"] == "У тебя нет ожидающих приглашений."
    assert members_while_closed == []
    assert button_data(visible_again, "Новый год")
    assert accepted["text"].endswith("Ты вступил в игру.")
    assert services.participants[game_id] == [BACKEND_USER_ID + 1]


async def test_a_delivered_invitation_can_be_declined_with_registration_closed(services: ChatServices) -> None:
    # arrange
    game_id, _, delivered = await _deliver_invitation(services)
    services.games[game_id]["state"] = "registration_closed"

    # act
    declined = await _click(services, delivered, "Отказаться", RECIPIENT_ID)

    # assert
    assert "Приглашение отклонено." in declined["text"]
    assert next(iter(services.invitations.values())).state == "declined"
    assert not services.participants.get(game_id)


async def test_invitation_back_clamps_the_page_if_the_inbox_shrinks(services: ChatServices) -> None:
    # arrange
    await _start(services)
    menu = await _start(services, RECIPIENT_ID)
    for number in range(1, 10):
        invitation_id = str(uuid4())
        game_id = services.add_game(BACKEND_USER_ID, f"Игра {number}")
        services.invitations[invitation_id] = StoredInvitation(invitation_id, game_id, RECIPIENT_LOGIN)
    first = await _click(services, menu, "Приглашения", RECIPIENT_ID)
    second = await _click(services, first, ">", RECIPIENT_ID)
    card = await _click(services, second, "Игра 9", RECIPIENT_ID)

    # act
    same_page = await _click(services, card, "Назад", RECIPIENT_ID)
    card = await _click(services, same_page, "Игра 9", RECIPIENT_ID)
    for invitation in list(services.invitations.values())[5:]:
        services.set_game_state(invitation.game_id, "registration_closed")
    remaining = await _click(services, card, "Назад", RECIPIENT_ID)
    root = await _click(services, remaining, "Назад", RECIPIENT_ID)

    # assert
    assert same_page["text"] == "Приглашения · 2/2"
    assert remaining["text"] == "Приглашения"
    assert len(reply_markup(remaining)["inline_keyboard"]) == 6
    assert button_data(root, "Приглашения")
    writes = [(method, mid) for method, chat_id, mid in services.telegram_writes if chat_id == RECIPIENT_ID]
    assert writes == [("sendMessage", menu["message_id"])] + [("editMessageText", menu["message_id"])] * 7
