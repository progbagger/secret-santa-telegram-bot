from asyncio.subprocess import Process
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest

from tests.functional.bot_support import COMMAND, bot_environment
from tests.functional.chat_support import (
    BACKEND_USER_ID,
    TELEGRAM_USER_ID,
    ChatServices,
    StoredInvitation,
    click_and_read,
    open_menu,
    reply_markup,
)
from tests.functional.http_support import run_process

pytestmark = pytest.mark.usefixtures("bot_postgres")
ORGANIZER = TELEGRAM_USER_ID
INVITED = TELEGRAM_USER_ID - 1
INVITED_BACKEND_ID = BACKEND_USER_ID + 1
GAME_NAME = "Зимний обмен"
LEAVE = "Покинуть игру"
CONFIRM = "Подтвердить выход"
RESULT = "Кому я дарю?"


@dataclass(frozen=True, slots=True)
class InvitedGame:
    id: str
    organizer_card: dict[str, Any]
    invited_menu: dict[str, Any]
    invitation: dict[str, Any]
    accepted: dict[str, Any]


async def _open_organizer_card(services: ChatServices, menu: dict[str, Any]) -> dict[str, Any]:
    listing = await click_and_read(services, menu, "Мои игры")
    return await click_and_read(services, listing, GAME_NAME)


async def _open_invitation(services: ChatServices, game_id: str) -> dict[str, Any]:
    invitation_id = str(uuid4())
    services.invitations[invitation_id] = StoredInvitation(invitation_id, game_id, f"telegram:{INVITED}")
    menu = await open_menu(services, user_id=INVITED)
    inbox = await click_and_read(services, menu, "Приглашения", user_id=INVITED)
    return await click_and_read(services, inbox, GAME_NAME, user_id=INVITED)


async def _create_invited_game(services: ChatServices) -> InvitedGame:
    organizer_menu = await open_menu(services)
    game_id = services.add_game(BACKEND_USER_ID, GAME_NAME)
    card = await _open_organizer_card(services, organizer_menu)
    joined = await click_and_read(services, card, "Участвовать")
    invitation = await _open_invitation(services, game_id)
    accepted = await click_and_read(services, invitation, "Вступить", user_id=INVITED)
    invited_menu = await open_menu(services, user_id=INVITED)
    return InvitedGame(game_id, joined, invited_menu, invitation, accepted)


@pytest.fixture
async def invited_game(services: ChatServices, bot: Process) -> InvitedGame:
    return await _create_invited_game(services)


async def _open_participation(services: ChatServices, menu: dict[str, Any]) -> dict[str, Any]:
    listing = await click_and_read(services, menu, "Моё участие", user_id=INVITED)
    return await click_and_read(services, listing, GAME_NAME, user_id=INVITED)


def _button_labels(message: dict[str, Any]) -> list[str]:
    return [button["text"] for row in reply_markup(message)["inline_keyboard"] for button in row]


def _leave_requests(services: ChatServices) -> list[str]:
    return [path for method, path in services.participation_requests if method == "DELETE"]


@pytest.mark.parametrize("registration_closed", [False, True], ids=["open", "closed"])
async def test_invited_participant_can_leave_before_the_draw(
    *, services: ChatServices, invited_game: InvitedGame, registration_closed: bool
) -> None:
    # arrange
    game = invited_game
    if registration_closed:
        await click_and_read(services, game.organizer_card, "Закрыть набор")
    card = await _open_participation(services, game.invited_menu)
    prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)

    # act
    left = await click_and_read(services, prompt, CONFIRM, user_id=INVITED)
    old_invitation = await click_and_read(services, game.invitation, "Вступить", user_id=INVITED)
    services.click(game.accepted, RESULT, chat_id=INVITED, user_id=INVITED)
    old_result = await services.next_callback_answer()

    # assert
    assert GAME_NAME in prompt["text"]
    assert "Ты вышел из состава игры." in left["text"]
    assert "У тебя нет активных участий в играх." in left["text"]
    assert left["message_id"] == game.invited_menu["message_id"]
    assert GAME_NAME not in _button_labels(left)
    assert "тебя больше нет в составе игры" in old_invitation["text"]
    assert RESULT not in _button_labels(old_invitation)
    assert old_result["text"] == "Результат по этой игре недоступен."
    assert not services.profile_reads
    assert services.participants[game.id] == [BACKEND_USER_ID]
    assert next(iter(services.invitations.values())).state == "accepted"
    assert _leave_requests(services) == [f"/api/v1/users/{INVITED_BACKEND_ID}/participations/{game.id}"]


@pytest.mark.usefixtures("bot")
@pytest.mark.parametrize("registration_closed", [False, True], ids=["open", "closed"])
async def test_organizer_can_leave_without_losing_control_of_the_game(
    *, services: ChatServices, registration_closed: bool
) -> None:
    # arrange
    menu = await open_menu(services)
    game_id = services.add_game(BACKEND_USER_ID, GAME_NAME)
    card = await _open_organizer_card(services, menu)
    assert "Выйти из состава" not in _button_labels(card)
    joined = await click_and_read(services, card, "Участвовать")
    if registration_closed:
        joined = await click_and_read(services, joined, "Закрыть набор")
    prompt = await click_and_read(services, joined, "Выйти из состава")

    # act
    left = await click_and_read(services, prompt, CONFIRM)
    assert not services.participants[game_id]
    reopened = await click_and_read(services, left, "Открыть набор снова") if registration_closed else left
    rejoined = await click_and_read(services, reopened, "Участвовать")
    services.click(prompt, CONFIRM)
    stale = await services.next_callback_answer()

    # assert
    assert "Ты вышел из состава игры." in left["text"]
    assert "Участников: 0" in left["text"]
    assert "Выйти из состава" not in _button_labels(left)
    assert RESULT not in _button_labels(left)
    assert services.games[game_id]["organizer_user_id"] == BACKEND_USER_ID
    assert "Участников: 1" in rejoined["text"]
    assert "Кнопка устарела" in stale["text"]
    assert services.participants[game_id] == [BACKEND_USER_ID]
    assert _leave_requests(services) == [f"/api/v1/users/{BACKEND_USER_ID}/participations/{game_id}"]


async def test_cancelled_and_foreign_confirmations_cannot_change_membership(
    services: ChatServices, invited_game: InvitedGame
) -> None:
    # arrange
    game = invited_game
    card = await _open_participation(services, game.invited_menu)
    prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)
    requests_before = services.participation_requests[:]

    # act
    services.click(prompt, CONFIRM, chat_id=-100, user_id=INVITED)
    group = await services.next_callback_answer()
    services.click(prompt, CONFIRM, chat_id=ORGANIZER, user_id=ORGANIZER)
    foreign = await services.next_callback_answer()
    requests_after = services.participation_requests[:]
    cancelled = await click_and_read(services, prompt, "Назад", user_id=INVITED)
    services.click(prompt, CONFIRM, chat_id=INVITED, user_id=INVITED)
    stale = await services.next_callback_answer()

    # assert
    assert "Открой личный чат" in group["text"]
    assert "Кнопка устарела" in foreign["text"]
    assert requests_after == requests_before
    assert LEAVE in _button_labels(cancelled)
    assert "Кнопка устарела" in stale["text"]
    assert services.participants[game.id] == [BACKEND_USER_ID, INVITED_BACKEND_ID]
    assert not _leave_requests(services)


async def test_repeat_confirmation_cannot_remove_a_participant_who_rejoined(
    services: ChatServices, invited_game: InvitedGame
) -> None:
    # arrange
    game = invited_game
    card = await _open_participation(services, game.invited_menu)
    prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)

    # act
    await click_and_read(services, prompt, CONFIRM, user_id=INVITED)
    new_invitation = await _open_invitation(services, game.id)
    rejoined = await click_and_read(services, new_invitation, "Вступить", user_id=INVITED)
    services.click(prompt, CONFIRM, chat_id=INVITED, user_id=INVITED)
    repeat = await services.next_callback_answer()

    # assert
    assert rejoined["text"].endswith("Ты вступил в игру.")
    assert "Кнопка устарела" in repeat["text"]
    assert services.participants[game.id] == [BACKEND_USER_ID, INVITED_BACKEND_ID]
    assert _leave_requests(services) == [f"/api/v1/users/{INVITED_BACKEND_ID}/participations/{game.id}"]


async def test_draw_completed_while_confirming_exit_preserves_membership_and_assignments(
    services: ChatServices, invited_game: InvitedGame
) -> None:
    # arrange
    game = invited_game
    closed = await click_and_read(services, game.organizer_card, "Закрыть набор")
    card = await _open_participation(services, game.invited_menu)
    prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)

    # act
    drawn = await click_and_read(services, closed, "Провести жеребьёвку")
    saved = services.game_draws[game.id][:]
    rejected = await click_and_read(services, prompt, CONFIRM, user_id=INVITED)

    # assert
    assert "Жеребьёвка уже проведена. Выйти из состава нельзя." in rejected["text"]
    assert LEAVE not in _button_labels(rejected)
    assert "Выйти из состава" not in _button_labels(drawn)
    assert RESULT in _button_labels(rejected)
    assert services.participants[game.id] == [BACKEND_USER_ID, INVITED_BACKEND_ID]
    assert services.game_draws[game.id] == saved
    assert _leave_requests(services) == [f"/api/v1/users/{INVITED_BACKEND_ID}/participations/{game.id}"]


@pytest.mark.parametrize("exit_committed", [True, False], ids=["response-lost", "request-rejected"])
async def test_uncertain_exit_is_checked_without_sending_a_second_delete(
    *, services: ChatServices, invited_game: InvitedGame, exit_committed: bool
) -> None:
    # arrange
    game = invited_game
    card = await _open_participation(services, game.invited_menu)
    prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)
    services.lose_leave_response = exit_committed
    services.reject_leave_request = not exit_committed

    # act
    refreshed = await click_and_read(services, prompt, CONFIRM, user_id=INVITED)

    # assert
    if exit_committed:
        assert "Тебя больше нет в составе игры." in refreshed["text"]
        assert LEAVE not in _button_labels(refreshed)
        assert services.participants[game.id] == [BACKEND_USER_ID]
    else:
        assert "Не удалось подтвердить выход." in refreshed["text"]
        assert LEAVE in _button_labels(refreshed)
        assert services.participants[game.id] == [BACKEND_USER_ID, INVITED_BACKEND_ID]
    assert _leave_requests(services) == [f"/api/v1/users/{INVITED_BACKEND_ID}/participations/{game.id}"]
    assert services.participation_requests[-1] == ("GET", f"/api/v1/users/{INVITED_BACKEND_ID}/participations")


async def test_accepted_invitation_can_be_found_after_restarting_the_bot(
    services: ChatServices, postgres_environment: dict[str, str]
) -> None:
    # arrange
    environment = bot_environment(services.url) | postgres_environment
    async with run_process(COMMAND, environment):
        game = await _create_invited_game(services)
        card = await _open_participation(services, game.invited_menu)
        previous_prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)
    services.messages.clear()

    # act
    async with run_process(COMMAND, environment):
        menu = await open_menu(services, user_id=INVITED)
        services.click(previous_prompt, CONFIRM, chat_id=INVITED, user_id=INVITED)
        stale = await services.next_callback_answer()
        card = await _open_participation(services, menu)
        prompt = await click_and_read(services, card, LEAVE, user_id=INVITED)
        left = await click_and_read(services, prompt, CONFIRM, user_id=INVITED)

    # assert
    assert "Кнопка устарела" in stale["text"]
    assert f"Игра «{GAME_NAME}»" in card["text"]
    assert "Ты вышел из состава игры." in left["text"]
    assert services.participants[game.id] == [BACKEND_USER_ID]
    assert len(services.registrations) == 2
    assert _leave_requests(services) == [f"/api/v1/users/{INVITED_BACKEND_ID}/participations/{game.id}"]


@pytest.mark.usefixtures("bot")
async def test_participation_card_returns_to_its_list_page(services: ChatServices) -> None:
    # arrange
    menu = await open_menu(services, user_id=INVITED)
    for number in range(1, 9):
        game_id = services.add_game(BACKEND_USER_ID + 1, f"Игра {number}")
        services.participants[game_id] = [BACKEND_USER_ID]
    first_page = await click_and_read(services, menu, "Моё участие", user_id=INVITED)

    # act
    second_page = await click_and_read(services, first_page, ">", user_id=INVITED)
    card = await click_and_read(services, second_page, "Игра 8", user_id=INVITED)
    restored_page = await click_and_read(services, card, "Назад", user_id=INVITED)

    # assert
    assert first_page["text"] == "Моё участие · 1/2"
    assert restored_page["text"] == second_page["text"] == "Моё участие · 2/2"
    assert _button_labels(restored_page) == _button_labels(second_page)
