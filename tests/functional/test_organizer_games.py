import asyncio
import json
import signal
from typing import Any

import pytest

from tests.functional.bot_support import CLIENT_SECRET, TELEGRAM_TOKEN
from tests.functional.chat_support import BACKEND_USER_ID, TELEGRAM_USER_ID, ChatServices, button_data, reply_markup

pytestmark = pytest.mark.usefixtures("bot", "bot_postgres")
GAMES_PATH = f"/api/v1/users/{BACKEND_USER_ID}/games"
GAME_NAME = "Зимний обмен"
MANAGEMENT_BUTTONS = {"Пригласить", "Участвовать", "Закрыть набор", "Открыть набор снова", "Провести жеребьёвку"}


async def open_menu(services: ChatServices, *, user_id: int = TELEGRAM_USER_ID) -> dict[str, Any]:
    services.send_start(user_id=user_id, chat_id=user_id)
    return await services.next_reply()


async def request_game_name(services: ChatServices) -> dict[str, Any]:
    services.click(await open_menu(services), "Создать игру")
    return await services.next_reply()


async def click_and_read(
    services: ChatServices, message: dict[str, Any], label: str, *, user_id: int = TELEGRAM_USER_ID
) -> dict[str, Any]:
    services.click(message, label, chat_id=user_id, user_id=user_id)
    await services.next_callback_answer()
    return await services.next_reply()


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


async def test_organizer_creates_game_and_reads_fresh_card_when_reopening_it(services: ChatServices) -> None:
    # arrange
    prompt = await request_game_name(services)
    markup = prompt["reply_markup"]
    if isinstance(markup, str):
        markup = json.loads(markup)
    assert markup["force_reply"]

    # act
    services.send_text("  Новый год  ", reply_to=prompt)
    created = await services.next_reply()
    (game_id,) = services.games
    services.click(created, "Мои игры")
    listing = await services.next_reply()
    services.click(listing, "Новый год")
    first_card = await services.next_reply()
    services.games[game_id]["state"] = "registration_closed"
    services.participants[game_id] = [BACKEND_USER_ID, BACKEND_USER_ID + 1]
    services.click(listing, "Новый год")
    updated_card = await services.next_reply()

    # assert
    assert created["text"] == "Игра «Новый год» создана. Набор открыт."
    assert first_card["text"] == "Игра «Новый год»\nНабор открыт\nУчастников: 0"
    assert updated_card["text"] == "Игра «Новый год»\nНабор закрыт\nУчастников: 2\nТы в числе участников."
    assert services.game_requests == [
        ("POST", GAMES_PATH, {"name": "Новый год"}),
        ("GET", GAMES_PATH, None),
        ("GET", f"{GAMES_PATH}/{game_id}", None),
        ("GET", f"{GAMES_PATH}/{game_id}/participants", None),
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


async def test_organizer_can_open_a_game_on_the_next_page(services: ChatServices) -> None:
    # arrange
    menu = await open_menu(services)
    for number in range(1, 12):
        services.add_game(BACKEND_USER_ID, f"Игра {number}")

    # act
    services.click(menu, "Мои игры")
    first_page = await services.next_reply()
    services.click(first_page, "Дальше →")
    second_page = await services.next_reply()
    services.click(second_page, "Игра 11")
    card = await services.next_reply()

    # assert
    assert first_page["text"] == "Мои игры · 1/2"
    assert second_page["text"] == "Мои игры · 2/2"
    assert card["text"] == "Игра «Игра 11»\nНабор открыт\nУчастников: 0"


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
    assert requests_after_invalid == []
    assert "создана" in created["text"]
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "а" * 120})]


@pytest.mark.parametrize("command", ["/cancel", "/start"])
async def test_leaving_name_input_invalidates_the_old_prompt(services: ChatServices, command: str) -> None:
    # arrange
    old_prompt = await request_game_name(services)

    # act
    services.send_text(command)
    menu = await services.next_reply()
    services.send_text("Старое название", reply_to=old_prompt)
    expired = await services.next_reply()

    # assert
    assert button_data(menu, "Создать игру")
    assert expired["text"] == "Этот запрос названия уже закрыт."
    assert not services.game_requests


async def test_duplicate_delivery_of_name_creates_only_one_game(services: ChatServices) -> None:
    # arrange
    prompt = await request_game_name(services)

    # act
    services.send_text("Обмен подарками", reply_to=prompt, deliveries=2)
    replies = [await services.next_reply() for _ in range(2)]

    # assert
    assert {reply["text"] for reply in replies} == {
        "Игра «Обмен подарками» создана. Набор открыт.",
        "Этот запрос названия уже закрыт.",
    }
    assert services.game_requests == [("POST", GAMES_PATH, {"name": "Обмен подарками"})]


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
        await open_menu(services, user_id=user_id)
    else:
        del services.games[game_id]

    # act
    services.click(listing, "Личная игра", chat_id=user_id, user_id=user_id)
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
    joined_again = await click_and_read(services, card, "Участвовать")
    closed = await click_and_read(services, joined, "Закрыть набор")
    closed_again = await click_and_read(services, joined, "Закрыть набор")
    reopened = await click_and_read(services, closed, "Открыть набор снова")
    stale_draw = await click_and_read(services, closed, "Провести жеребьёвку")

    # assert
    assert management_buttons(card) == {"Пригласить", "Участвовать", "Закрыть набор"}
    assert management_buttons(joined) == management_buttons(reopened) == {"Пригласить", "Закрыть набор"}
    assert management_buttons(closed) == {"Открыть набор снова", "Провести жеребьёвку"}
    assert joined["text"] == joined_again["text"] == reopened["text"]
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
async def test_draw_with_fewer_than_two_participants_keeps_registration_closed(
    services: ChatServices, participant_count: int
) -> None:
    # arrange
    game_id, card = await open_game_for_management(services)
    services.participants[game_id] = [BACKEND_USER_ID] if participant_count else []
    closed = await click_and_read(services, card, "Закрыть набор")

    # act
    rejected = await click_and_read(services, closed, "Провести жеребьёвку")

    # assert
    assert rejected["text"].startswith("Для жеребьёвки нужны как минимум два участника.")
    assert "Набор закрыт" in rejected["text"]
    assert f"Участников: {participant_count}" in rejected["text"]
    assert "Жеребьёвка проведена" not in rejected["text"]
    assert management_buttons(rejected) == management_buttons(closed)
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
        await open_menu(services, user_id=actor)
    else:
        del services.games[game_id]

    # act
    services.click(card, "Закрыть набор", chat_id=-100)
    group = await services.next_callback_answer()
    rejected = await click_and_read(services, card, "Закрыть набор", user_id=actor)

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
