import asyncio
import signal
from typing import Any

import pytest

from tests.functional.bot_support import CLIENT_SECRET, TELEGRAM_TOKEN
from tests.functional.chat_support import (
    BACKEND_USER_ID,
    TELEGRAM_USER_ID,
    ChatServices,
    assert_main_menu_keyboard,
    button_data,
    click_and_read,
    open_menu,
    reply_markup,
)

pytestmark = pytest.mark.usefixtures("bot", "bot_postgres")
GAMES_PATH = f"/api/v1/users/{BACKEND_USER_ID}/games"
GAME_NAME = "Зимний обмен"
MANAGEMENT_BUTTONS = {"Пригласить", "Участвовать", "Закрыть набор", "Открыть набор снова", "Провести жеребьёвку"}


async def request_game_name(services: ChatServices) -> dict[str, Any]:
    return await click_and_read(services, await open_menu(services), "Создать игру")


async def open_game_for_management(services: ChatServices) -> tuple[str, dict[str, Any]]:
    menu = await open_menu(services)
    game_id = services.add_game(BACKEND_USER_ID, GAME_NAME)
    listing = await click_and_read(services, menu, "Мои игры")
    return game_id, await click_and_read(services, listing, GAME_NAME)


def management_buttons(reply: dict[str, Any]) -> set[str]:
    return {
        button["text"]
        for row in reply_markup(reply)["inline_keyboard"]
        for button in row
        if button["text"] in MANAGEMENT_BUTTONS
    }


@pytest.mark.parametrize("use_reply", [False, True], ids=["plain-message", "reply"])
async def test_organizer_creates_game_and_reads_fresh_card_when_reopening_it(
    services: ChatServices, use_reply: bool
) -> None:
    # arrange
    prompt = await request_game_name(services)

    # act
    services.send_text("  Новый год  ", reply_to=prompt if use_reply else None)
    created = await services.next_reply()
    (game_id,) = services.games
    listing = await click_and_read(services, created, "Мои игры")
    first_card = await click_and_read(services, listing, "Новый год")
    services.games[game_id]["state"] = "registration_closed"
    services.participants[game_id] = [BACKEND_USER_ID, BACKEND_USER_ID + 1]
    listing = await click_and_read(services, first_card, "Назад")
    updated_card = await click_and_read(services, listing, "Новый год")

    # assert
    assert "force_reply" not in reply_markup(prompt)
    assert button_data(prompt, "Назад")
    assert created["message_id"] != prompt["message_id"]
    assert first_card["message_id"] == updated_card["message_id"] == created["message_id"]
    new_messages = [mid for method, _, mid in services.telegram_writes if method == "sendMessage"]
    assert new_messages[1:] == [prompt["message_id"], created["message_id"]]
    assert created["text"] == "Игра «Новый год» создана. Набор открыт."
    assert first_card["text"] == "Игра «Новый год»\nНабор открыт\nУчастников: 0"
    assert updated_card["text"] == "Игра «Новый год»\nНабор закрыт\nУчастников: 2\nТы в числе участников."
    assert services.game_requests == [
        ("POST", GAMES_PATH, {"name": "Новый год"}),
        ("GET", GAMES_PATH, None),
        ("GET", f"{GAMES_PATH}/{game_id}", None),
        ("GET", f"{GAMES_PATH}/{game_id}/participants", None),
        ("GET", GAMES_PATH, None),
        ("GET", f"{GAMES_PATH}/{game_id}", None),
        ("GET", f"{GAMES_PATH}/{game_id}/participants", None),
    ]


async def test_list_indicates_no_games_when_only_another_organizer_has_games(services: ChatServices) -> None:
    # arrange
    services.add_game(BACKEND_USER_ID + 1, "Чужая игра")
    menu = await open_menu(services)

    # act
    services.click(menu, "Мои игры")
    listing = await services.next_reply()

    # assert
    assert listing["text"] == "У тебя пока нет игр. Нажми «Создать игру», чтобы начать."
    assert button_data(listing, "Создать игру")
    assert services.game_requests == [("GET", GAMES_PATH, None)]


async def test_games_pagination_returns_to_the_previous_page_after_card_actions(services: ChatServices) -> None:
    # arrange
    menu = await open_menu(services)
    writes_before = len(services.telegram_writes)
    for number in range(1, 12):
        services.add_game(BACKEND_USER_ID, f"Игра {number}")

    # act
    first_page = await click_and_read(services, menu, "Мои игры")
    second_page = await click_and_read(services, first_page, ">")
    card = await click_and_read(services, second_page, "Игра 11")
    joined = await click_and_read(services, card, "Участвовать")
    back_to_list = await click_and_read(services, joined, "Назад")
    previous_page = await click_and_read(services, back_to_list, "<")
    back_to_main = await click_and_read(services, previous_page, "Назад")

    # assert
    assert first_page["text"] == "Мои игры · 1/2"
    assert second_page["text"] == "Мои игры · 2/2"
    assert card["text"] == "Игра «Игра 11»\nНабор открыт\nУчастников: 0"
    assert back_to_list["text"] == second_page["text"]
    assert previous_page["text"] == first_page["text"]
    assert reply_markup(back_to_main) == reply_markup(menu)
    assert reply_markup(first_page)["inline_keyboard"][-2][0]["text"] == ">"
    assert reply_markup(second_page)["inline_keyboard"][-2][0]["text"] == "<"
    assert len(reply_markup(first_page)["inline_keyboard"]) == 8
    writes = services.telegram_writes[writes_before:]
    assert [(method, mid) for method, _, mid in writes] == [("editMessageText", menu["message_id"])] * 7


@pytest.mark.parametrize("invalid", ["   ", "а" * 121], ids=["blank", "too-long"])
async def test_invalid_name_makes_no_request_and_can_be_corrected(services: ChatServices, invalid: str) -> None:
    # arrange
    prompt = await request_game_name(services)

    # act
    services.send_text(invalid, reply_to=prompt)
    correction = await services.next_reply()
    requests_after_invalid = services.game_requests[:]
    services.send_text("а" * 120, reply_to=correction)
    created = await services.next_reply()

    # assert
    assert "от 1 до 120 символов" in correction["text"]
    assert button_data(correction, "Назад")
    assert len({prompt["message_id"], correction["message_id"], created["message_id"]}) == 3
    assert requests_after_invalid == []
    assert "создана" in created["text"]
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "а" * 120})]


@pytest.mark.parametrize("action", ["/cancel", "/start", "Назад"])
async def test_leaving_name_input_invalidates_the_old_prompt(services: ChatServices, action: str) -> None:
    # arrange
    old_prompt = await request_game_name(services)

    # act
    if action == "Назад":
        menu = await click_and_read(services, old_prompt, action)
    else:
        services.send_text(action)
        if action == "/start":
            assert_main_menu_keyboard(await services.next_reply())
        menu = await services.next_reply()
    services.send_text("Старое название", reply_to=old_prompt)
    refreshed = await click_and_read(services, menu, "Мои игры")

    # assert
    assert button_data(menu, "Создать игру")
    assert "нет игр" in refreshed["text"]
    assert services.game_requests == [("GET", GAMES_PATH, None)]


async def test_duplicate_delivery_of_name_creates_only_one_game(services: ChatServices) -> None:
    # arrange
    prompt = await request_game_name(services)

    # act
    services.send_text("Обмен подарками", deliveries=2)
    created = await services.next_reply()
    listing = await click_and_read(services, created, "Мои игры")

    # assert
    assert created["text"] == "Игра «Обмен подарками» создана. Набор открыт."
    assert button_data(listing, "Обмен подарками")
    new_messages = [mid for method, _, mid in services.telegram_writes if method == "sendMessage"]
    assert new_messages[1:] == [prompt["message_id"], created["message_id"]]
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "Обмен подарками"}), ("GET", GAMES_PATH, None)]


async def test_main_menu_button_opens_a_new_menu_from_a_game_card(services: ChatServices) -> None:
    # arrange
    _, card = await open_game_for_management(services)
    writes_before = len(services.telegram_writes)
    requests_before = services.game_requests[:]

    # act
    services.send_text("Главное меню")
    menu = await services.next_reply()

    # assert
    assert button_data(menu, "Создать игру")
    assert button_data(menu, "Мои игры")
    assert menu["message_id"] != card["message_id"]
    assert services.telegram_writes[writes_before:] == [("sendMessage", TELEGRAM_USER_ID, menu["message_id"])]
    assert services.game_requests == requests_before


async def test_game_named_main_menu_is_created_only_once_after_confirmation(services: ChatServices) -> None:
    # arrange
    prompt = await request_game_name(services)

    # act
    services.send_text("Главное меню", deliveries=2)
    warning = await services.next_reply()
    requests_before_confirmation = services.game_requests[:]
    services.click(warning, "Создать игру")
    services.click(warning, "Создать игру")
    await services.next_callback_answer()
    await services.next_callback_answer()
    created = await services.next_reply()

    # assert
    assert not requests_before_confirmation
    assert warning["message_id"] != prompt["message_id"]
    assert "Создать игру с названием «Главное меню»" in warning["text"]
    assert button_data(warning, "В главное меню")
    assert created["text"] == "Игра «Главное меню» создана. Набор открыт."
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "Главное меню"})]


async def test_returning_to_main_menu_cancels_the_name_and_invalidates_the_confirmation(services: ChatServices) -> None:
    # arrange
    await request_game_name(services)
    services.send_text("Главное меню")
    warning = await services.next_reply()

    # act
    menu = await click_and_read(services, warning, "В главное меню")
    next_prompt = await click_and_read(services, menu, "Создать игру")
    services.click(warning, "Создать игру")
    await services.next_callback_answer()
    services.send_text("Обмен подарками", reply_to=next_prompt)
    created = await services.next_reply()

    # assert
    assert button_data(menu, "Мои игры")
    assert created["text"] == "Игра «Обмен подарками» создана. Набор открыт."
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "Обмен подарками"})]


async def test_old_back_button_and_another_chat_do_not_cancel_the_current_prompt(services: ChatServices) -> None:
    # arrange
    initial = await request_game_name(services)
    services.send_text("  ")
    correction = await services.next_reply()

    # act
    services.click(initial, "Назад")
    await services.next_callback_answer()
    services.send_text("Чужая игра", user_id=TELEGRAM_USER_ID - 1)
    services.send_text("/unknown")
    services.send_text("Обмен подарками")
    created = await services.next_reply()
    card = await click_and_read(services, created, "Открыть карточку")
    root = await click_and_read(services, card, "Назад")

    # assert
    assert "от 1 до 120 символов" in correction["text"]
    assert created["text"] == "Игра «Обмен подарками» создана. Набор открыт."
    assert button_data(root, "Создать игру")
    assert [request for request in services.game_requests if request[0] == "POST"] == [
        ("POST", GAMES_PATH, {"name": "Обмен подарками"})
    ]


async def test_lost_create_response_suggests_reading_list_without_retrying_post(
    services: ChatServices, bot: asyncio.subprocess.Process
) -> None:
    # arrange
    services.lose_create_response = True
    prompt = await request_game_name(services)

    # act
    services.send_text("Зимняя встреча", reply_to=prompt)
    uncertain = await services.next_reply()
    services.click(uncertain, "Мои игры")
    listing = await services.next_reply()
    bot.send_signal(signal.SIGTERM)
    output, _ = await asyncio.wait_for(bot.communicate(), timeout=10)

    # assert
    assert "Не удалось подтвердить создание игры" in uncertain["text"]
    assert button_data(listing, "Зимняя встреча")
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "Зимняя встреча"}), ("GET", GAMES_PATH, None)]
    assert "Зимняя встреча".encode() not in output
    assert TELEGRAM_TOKEN.encode() not in output
    assert CLIENT_SECRET.encode() not in output


async def test_validation_error_from_backend_does_not_confirm_creation(services: ChatServices) -> None:
    # arrange
    services.reject_game_name = True
    prompt = await request_game_name(services)

    # act
    services.send_text("Название", reply_to=prompt)
    rejected = await services.next_reply()

    # assert
    assert "Название не подошло" in rejected["text"]
    assert not services.games
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "Название"})]


@pytest.mark.parametrize("foreign", [True, False], ids=["wrong-organizer", "deleted-game"])
async def test_an_inaccessible_game_button_never_opens_the_card(services: ChatServices, foreign: bool) -> None:
    # arrange
    game_id = services.add_game(BACKEND_USER_ID, "Личная игра")
    services.click(await open_menu(services), "Мои игры")
    listing = await services.next_reply()
    user_id, organizer_id = TELEGRAM_USER_ID, BACKEND_USER_ID
    if foreign:
        user_id += 1
        organizer_id += 1
        target = await open_menu(services, user_id=user_id)
    else:
        del services.games[game_id]
        target = listing

    # act
    services.send_callback(target, button_data(listing, "Личная игра"), chat_id=user_id, user_id=user_id)
    reply = await services.next_reply()

    # assert
    assert reply["text"] == "Игра недоступна. Открой «Мои игры» ещё раз."
    assert services.game_requests == [
        ("GET", GAMES_PATH, None),
        ("GET", f"/api/v1/users/{organizer_id}/games/{game_id}", None),
    ]


async def test_an_organizer_button_in_a_group_does_not_request_games(services: ChatServices) -> None:
    # arrange
    menu = await open_menu(services)

    # act
    services.click(menu, "Мои игры", chat_id=-100)
    answer = await services.next_callback_answer()

    # assert
    assert answer["text"] == "Открой личный чат с ботом и отправь /start."
    assert not services.game_requests


async def test_organizer_can_join_close_and_reopen_registration(services: ChatServices) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)

    # act
    joined = await click_and_read(services, card, "Участвовать")
    services.click(card, "Участвовать")
    await services.next_callback_answer()
    joined_again = await asyncio.wait_for(services.unmodified_edits.get(), timeout=10)
    closed = await click_and_read(services, joined, "Закрыть набор")
    closed_again = await click_and_read(services, joined, "Закрыть набор")
    reopened = await click_and_read(services, closed, "Открыть набор снова")
    stale_draw = await click_and_read(services, closed, "Провести жеребьёвку")

    # assert
    assert management_buttons(card) == {"Пригласить", "Участвовать", "Закрыть набор"}
    assert management_buttons(joined) == management_buttons(reopened) == {"Пригласить", "Закрыть набор"}
    assert management_buttons(closed) == {"Открыть набор снова", "Провести жеребьёвку"}
    assert joined["message_id"] == joined_again
    assert joined["text"] == reopened["text"]
    assert joined["text"].endswith("Участников: 1\nТы в числе участников.")
    assert "Набор закрыт" in closed["text"]
    assert "Кнопка устарела" in closed_again["text"]
    assert "Кнопка устарела" in stale_draw["text"]
    assert "Набор открыт" in stale_draw["text"]
    assert services.participants[game_id] == [BACKEND_USER_ID]
    assert services.games[game_id]["state"] == "registration_open"
    assert not services.game_draws
    path = f"{GAMES_PATH}/{game_id}"
    assert [request for request in services.game_requests if request[0] != "GET"] == [
        ("PUT", f"{path}/participants/{BACKEND_USER_ID}", None),
        ("PUT", f"{path}/participants/{BACKEND_USER_ID}", None),
        ("POST", f"{path}/registration/close", None),
        ("POST", f"{path}/registration/reopen", None),
    ]


async def test_concurrent_draw_clicks_leave_only_the_public_game_card(services: ChatServices) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)
    await open_menu(services, user_id=TELEGRAM_USER_ID + 1)
    services.participants[game_id] = [BACKEND_USER_ID, BACKEND_USER_ID + 1]
    closed = await click_and_read(services, card, "Закрыть набор")

    # act
    services.click(closed, "Провести жеребьёвку")
    services.click(closed, "Провести жеребьёвку")
    await services.next_callback_answer()
    await services.next_callback_answer()
    completed, repeated = await services.next_reply(), await services.next_reply()
    old_reopen = await click_and_read(services, closed, "Открыть набор снова")

    # assert
    assert completed["text"] == f"Игра «{GAME_NAME}»\nЖеребьёвка проведена\nУчастников: 2\nТы в числе участников."
    assert repeated["text"] == f"Жеребьёвка уже проведена.\n\n{completed['text']}"
    assert old_reopen["text"].endswith(completed["text"])
    assert int(completed["chat_id"]) == int(repeated["chat_id"]) == TELEGRAM_USER_ID
    assert management_buttons(completed) == management_buttons(repeated) == management_buttons(old_reopen) == set()
    assert services.game_draws[game_id] == [
        (BACKEND_USER_ID, BACKEND_USER_ID + 1),
        (BACKEND_USER_ID + 1, BACKEND_USER_ID),
    ]
    assert services.games[game_id]["state"] == "drawn"
    assert services.game_requests.count(("POST", f"{GAMES_PATH}/{game_id}/draw", None)) == 1
    assert all(not path.endswith("/draw-result") for _, path, _ in services.game_requests)


@pytest.mark.parametrize("participant_count", [0, 1])
async def test_draw_with_fewer_than_two_participants_shows_an_alert_without_editing_the_card(
    services: ChatServices, participant_count: int
) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)
    services.participants[game_id] = [BACKEND_USER_ID] if participant_count else []
    closed = await click_and_read(services, card, "Закрыть набор")
    writes_before = services.telegram_writes[:]

    # act
    services.click(closed, "Провести жеребьёвку")
    alert = await services.next_callback_answer()

    # assert
    assert alert["text"] == "Для жеребьёвки нужны как минимум два участника."
    assert alert["show_alert"] in (True, "true")
    assert services.telegram_writes == writes_before
    assert services.messages[(TELEGRAM_USER_ID, closed["message_id"])] == closed
    assert services.games[game_id]["state"] == "registration_closed"
    assert not services.game_draws


async def test_draw_rejected_after_external_reopening_shows_fresh_card(services: ChatServices) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)
    services.participants[game_id] = [BACKEND_USER_ID, BACKEND_USER_ID + 1]
    closed = await click_and_read(services, card, "Закрыть набор")
    gate = services.game_change_gate = asyncio.Event()
    services.game_change_started.clear()

    # act
    services.click(closed, "Провести жеребьёвку")
    try:
        await asyncio.wait_for(services.game_change_started.wait(), timeout=10)
        services.set_game_state(game_id, "registration_open")
        services.participants[game_id].pop()
    finally:
        gate.set()
    rejected = await services.next_reply()

    # assert
    assert "Чтобы провести жеребьёвку, сначала закрой набор." in rejected["text"]
    assert "Набор открыт\nУчастников: 1" in rejected["text"]
    assert "Жеребьёвка проведена" not in rejected["text"]
    assert management_buttons(rejected) == {"Пригласить", "Закрыть набор"}
    assert services.game_requests[-3:] == [
        ("POST", f"{GAMES_PATH}/{game_id}/draw", None),
        ("GET", f"{GAMES_PATH}/{game_id}", None),
        ("GET", f"{GAMES_PATH}/{game_id}/participants", None),
    ]
    assert not services.game_draws


@pytest.mark.parametrize("foreign", [True, False], ids=["foreign", "deleted"])
async def test_management_button_for_inaccessible_game_does_not_change_it(
    services: ChatServices, foreign: bool
) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)
    actor = TELEGRAM_USER_ID
    if foreign:
        actor += 1
        target = await open_menu(services, user_id=actor)
    else:
        del services.games[game_id]
        target = card

    # act
    services.click(card, "Закрыть набор", chat_id=-100)
    group = await services.next_callback_answer()
    services.send_callback(target, button_data(card, "Закрыть набор"), chat_id=actor, user_id=actor)
    rejected = await services.next_reply()

    # assert
    assert group["text"] == "Открой личный чат с ботом и отправь /start."
    assert rejected["text"] == "Игра недоступна. Открой «Мои игры» ещё раз."
    assert all(method == "GET" for method, _, _ in services.game_requests)
    if foreign:
        assert services.games[game_id]["state"] == "registration_open"
        assert services.game_requests[-1][1] == f"/api/v1/users/{BACKEND_USER_ID + 1}/games/{game_id}"


@pytest.mark.parametrize("failed_refresh", [False, True], ids=["fresh-card", "retry-card"])
async def test_lost_management_response_does_not_repeat_the_request(
    services: ChatServices, failed_refresh: bool
) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)
    services.lose_game_change_response = True
    services.fail_game_refresh = failed_refresh

    # act
    uncertain = await click_and_read(services, card, "Закрыть набор")
    if failed_refresh:
        services.game_card_unavailable = False
        refreshed = await click_and_read(services, uncertain, "Открыть карточку")
    else:
        refreshed = uncertain

    # assert
    assert uncertain["text"].startswith("Не удалось подтвердить действие.")
    assert "Набор закрыт" in refreshed["text"]
    assert management_buttons(refreshed) == {"Открыть набор снова", "Провести жеребьёвку"}
    assert services.game_requests.count(("POST", f"{GAMES_PATH}/{game_id}/registration/close", None)) == 1
