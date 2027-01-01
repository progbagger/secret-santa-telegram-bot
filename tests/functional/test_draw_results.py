import asyncio
import signal
from asyncio.subprocess import Process
from typing import Any

import pytest

from tests.functional.bot_support import COMMAND, bot_environment
from tests.functional.chat_support import (
    BACKEND_USER_ID,
    TELEGRAM_USER_ID,
    ChatServices,
    assert_main_menu_keyboard,
    click_and_read,
    open_menu,
    reply_markup,
)
from tests.functional.http_support import run_process

pytestmark = pytest.mark.usefixtures("bot_postgres")
RESULT_BUTTON = "Кому я дарю?"
GAME_NAME = "Зимний обмен"
ORGANIZER = TELEGRAM_USER_ID
INVITED = TELEGRAM_USER_ID - 1
ORGANIZER_NAME = "Олег Новогодний"
INVITED_NAME = "Лена <Зима> & Ко"
NOT_FOUND = "Результат по этой игре недоступен."


def _set_profiles(services: ChatServices) -> None:
    services.telegram_profiles[ORGANIZER] = {"first_name": "Олег", "last_name": "Новогодний"}
    services.telegram_profiles[INVITED] = {"first_name": INVITED_NAME}


def _result_reads(services: ChatServices) -> list[str]:
    return [path for method, path, _ in services.game_requests if method == "GET" and path.endswith("/draw-result")]


def _result_path(backend_user_id: int, game_id: str) -> str:
    return f"/api/v1/users/{backend_user_id}/games/{game_id}/draw-result"


def _has_result_button(card: dict[str, Any]) -> bool:
    return any(button["text"] == RESULT_BUTTON for row in reply_markup(card)["inline_keyboard"] for button in row)


async def _result_alert(services: ChatServices, card: dict[str, Any], user_id: int = ORGANIZER) -> dict[str, Any]:
    services.click(card, RESULT_BUTTON, chat_id=user_id, user_id=user_id)
    return await services.next_callback_answer()


async def _open_card(services: ChatServices, menu: dict[str, Any]) -> dict[str, Any]:
    listing = await click_and_read(services, menu, "Мои игры")
    return await click_and_read(services, listing, GAME_NAME)


async def _invite_and_join(services: ChatServices, organizer_card: dict[str, Any]) -> dict[str, Any]:
    screen = await click_and_read(services, organizer_card, "Пригласить")
    prompt = await services.next_reply()
    selection = reply_markup(prompt)["keyboard"][0][0]["request_users"]
    services.share_users(selection["request_id"], INVITED)
    delivered = await services.next_reply()
    assert "Доставлено: 1." in (await services.next_reply())["text"]
    services.click(screen, "Назад")
    await services.next_callback_answer()
    assert_main_menu_keyboard(await services.next_reply())
    await services.next_reply()
    return await click_and_read(services, delivered, "Вступить", user_id=INVITED)


async def _stop_bot(process: Process) -> bytes:
    process.send_signal(signal.SIGTERM)
    output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
    assert process.returncode == 0
    return output


async def test_two_participants_see_only_their_recipient_again_after_a_restart(
    services: ChatServices, postgres_environment: dict[str, str]
) -> None:
    # arrange
    _set_profiles(services)
    environment = bot_environment(services.url) | postgres_environment

    # act
    async with run_process(COMMAND, environment) as first_bot:
        menu = await open_menu(services)
        prompt = await click_and_read(services, menu, "Создать игру")
        services.send_text(GAME_NAME, reply_to=prompt)
        created = await services.next_reply()
        card = await click_and_read(services, created, "Открыть карточку")
        joined = await click_and_read(services, card, "Участвовать")
        await open_menu(services, user_id=INVITED)
        invited_card = await _invite_and_join(services, joined)
        closed = await click_and_read(services, joined, "Закрыть набор")
        drawn = await click_and_read(services, closed, "Провести жеребьёвку")
        reads_before_clicks = _result_reads(services)
        organizer_result = await click_and_read(services, drawn, RESULT_BUTTON)
        invited_result = await click_and_read(services, invited_card, RESULT_BUTTON, user_id=INVITED)
        first_log = await _stop_bot(first_bot)

    async with run_process(COMMAND, environment) as restarted_bot:
        organizer_replay = await click_and_read(services, drawn, RESULT_BUTTON)
        invited_replay = await click_and_read(services, invited_card, RESULT_BUTTON, user_id=INVITED)
        restarted_log = await _stop_bot(restarted_bot)

    # assert
    assert not reads_before_clicks
    assert not _has_result_button(card)
    assert "Жеребьёвка проведена" in drawn["text"]
    assert ORGANIZER_NAME not in drawn["text"] and INVITED_NAME not in drawn["text"]
    organizer_message = f'Ты даришь: <a href="tg://user?id={INVITED}">Лена &lt;Зима&gt; &amp; Ко</a>'
    invited_message = f'Ты даришь: <a href="tg://user?id={ORGANIZER}">{ORGANIZER_NAME}</a>'
    assert organizer_result["text"] == organizer_replay["text"] == organizer_message
    assert invited_result["text"] == invited_replay["text"] == invited_message
    assert int(organizer_result["chat_id"]) == int(organizer_replay["chat_id"]) == ORGANIZER
    assert int(invited_result["chat_id"]) == int(invited_replay["chat_id"]) == INVITED
    for reply in (organizer_result, invited_result, organizer_replay, invited_replay):
        assert reply["protect_content"] in (True, "true")
        assert reply["parse_mode"] == "HTML"
    (game_id,) = services.games
    expected_reads = [_result_path(BACKEND_USER_ID, game_id), _result_path(BACKEND_USER_ID + 1, game_id)]
    assert _result_reads(services) == expected_reads * 2
    assert services.profile_reads == [INVITED, ORGANIZER, INVITED, ORGANIZER]
    log = first_log + restarted_log
    for value in (ORGANIZER_NAME, INVITED_NAME, f"telegram:{ORGANIZER}", f"telegram:{INVITED}", "Ты даришь:"):
        assert value.encode() not in log


@pytest.fixture
async def drawn_game(services: ChatServices, bot: Process) -> tuple[str, dict[str, Any]]:
    menu = await open_menu(services)
    await open_menu(services, user_id=INVITED)
    _set_profiles(services)
    game_id = services.add_game(BACKEND_USER_ID, GAME_NAME)
    services.participants[game_id] = [BACKEND_USER_ID, BACKEND_USER_ID + 1]
    services.game_draws[game_id] = [
        (BACKEND_USER_ID, BACKEND_USER_ID + 1),
        (BACKEND_USER_ID + 1, BACKEND_USER_ID),
    ]
    services.set_game_state(game_id, "drawn")
    return game_id, await _open_card(services, menu)


@pytest.mark.usefixtures("bot")
@pytest.mark.parametrize("state", ["registration_open", "registration_closed"])
async def test_participant_sees_that_draw_is_pending(services: ChatServices, state: str) -> None:
    # arrange
    menu = await open_menu(services)
    game_id = services.add_game(BACKEND_USER_ID, GAME_NAME)
    services.participants[game_id] = [BACKEND_USER_ID]
    services.set_game_state(game_id, state)
    card = await _open_card(services, menu)

    # act
    pending = await _result_alert(services, card)

    # assert
    assert "Жеребьёвка ещё не проведена" in pending["text"]
    assert _result_reads(services) == [_result_path(BACKEND_USER_ID, game_id)]
    assert not services.profile_reads


async def test_group_foreign_button_and_unconfirmed_chat_do_not_request_results(
    services: ChatServices, drawn_game: tuple[str, dict[str, Any]]
) -> None:
    # arrange
    _, card = drawn_game

    # act
    services.click(card, RESULT_BUTTON, chat_id=-100)
    group = await services.next_callback_answer()
    services.click(card, RESULT_BUTTON, chat_id=INVITED, user_id=INVITED)
    foreign = await services.next_callback_answer()
    services.click(card, RESULT_BUTTON, chat_id=INVITED, user_id=ORGANIZER)
    unconfirmed = await services.next_callback_answer()

    # assert
    assert group["text"] == "Открой личный чат с ботом и отправь /start."
    assert foreign["text"] == NOT_FOUND
    assert "отправь /start" in unconfirmed["text"]
    assert not _result_reads(services)
    assert not services.profile_reads


@pytest.mark.parametrize("deleted", [False, True], ids=["organizer-not-a-participant", "deleted-game"])
async def test_old_button_cannot_get_result_for_missing_game_or_nonmember_organizer(
    services: ChatServices, drawn_game: tuple[str, dict[str, Any]], deleted: bool
) -> None:
    # arrange
    game_id, old_card = drawn_game
    if deleted:
        del services.games[game_id]
    else:
        services.participants[game_id].remove(BACKEND_USER_ID)
        menu = await open_menu(services)
        assert not _has_result_button(await _open_card(services, menu))

    # act
    response = await _result_alert(services, old_card)

    # assert
    assert response["text"] == NOT_FOUND
    assert _result_reads(services) == [_result_path(BACKEND_USER_ID, game_id)]
    assert not services.profile_reads


@pytest.mark.usefixtures("bot")
async def test_former_participant_cannot_get_result_from_their_join_card(services: ChatServices) -> None:
    # arrange
    menu = await open_menu(services)
    await open_menu(services, user_id=INVITED)
    game_id = services.add_game(BACKEND_USER_ID, GAME_NAME)
    joined_card = await _invite_and_join(services, await _open_card(services, menu))
    services.participants[game_id].remove(BACKEND_USER_ID + 1)

    # act
    response = await _result_alert(services, joined_card, INVITED)

    # assert
    assert response["text"] == NOT_FOUND
    assert _result_reads(services) == [_result_path(BACKEND_USER_ID + 1, game_id)]
    assert not services.profile_reads


async def test_result_can_be_requested_again_after_a_backend_error(
    services: ChatServices, drawn_game: tuple[str, dict[str, Any]]
) -> None:
    # arrange
    game_id, card = drawn_game
    services.draw_result_unavailable = True

    # act
    unavailable = await _result_alert(services, card)
    services.draw_result_unavailable = False
    success = await click_and_read(services, card, RESULT_BUTTON)

    # assert
    assert unavailable["text"].startswith("Сейчас не удалось загрузить результат.")
    assert "Лена &lt;Зима&gt; &amp; Ко" in success["text"]
    assert _result_reads(services) == [_result_path(BACKEND_USER_ID, game_id)] * 2
    assert services.profile_reads == [INVITED]


@pytest.mark.parametrize(
    "cause", ["foreign-login", "mismatched-id", "missing-profile", "wrong-chat", "noncanonical-login"]
)
async def test_unverified_recipient_is_not_displayed(
    services: ChatServices, drawn_game: tuple[str, dict[str, Any]], cause: str
) -> None:
    # arrange
    game_id, card = drawn_game
    key = (game_id, BACKEND_USER_ID)
    match cause:
        case "foreign-login":
            services.draw_result_overrides[key] = {"recipient_login": "platform:unknown-person"}
        case "mismatched-id":
            services.draw_result_overrides[key] = {"recipient_login": f"telegram:{ORGANIZER}"}
        case "missing-profile":
            del services.telegram_profiles[INVITED]
        case "wrong-chat":
            services.telegram_profiles[INVITED]["id"] = ORGANIZER
        case "noncanonical-login":
            services.draw_result_overrides[key] = {"recipient_login": f"telegram:0{INVITED}"}

    # act
    response = await _result_alert(services, card)

    # assert
    assert "не удалось показать получателя в Telegram" in response["text"]
    assert str(ORGANIZER) not in response["text"] and str(INVITED) not in response["text"]
    assert ORGANIZER_NAME not in response["text"] and INVITED_NAME not in response["text"]
    assert "platform:unknown-person" not in response["text"]
    assert services.profile_reads == ([INVITED] if cause in {"missing-profile", "wrong-chat"} else [])


async def test_telegram_send_error_does_not_log_the_result(
    services: ChatServices, drawn_game: tuple[str, dict[str, Any]], bot: Process
) -> None:
    # arrange
    _, card = drawn_game
    rejected = services.reject_protected_message = asyncio.Event()

    # act
    services.click(card, RESULT_BUTTON)
    await asyncio.wait_for(rejected.wait(), timeout=10)
    log = await _stop_bot(bot)

    # assert
    assert "Не удалось отправить личный результат".encode() in log
    assert "Ты даришь:".encode() not in log
    assert "Лена".encode() not in log
    assert str(INVITED).encode() not in log
