import asyncio
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID
from weakref import WeakValueDictionary

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Message

from secret_santa_telegram_bot import games
from secret_santa_telegram_bot.games import GameAction, GameActionStatus
from secret_santa_telegram_bot.handlers.draw_results import draw_result_button
from secret_santa_telegram_bot.handlers.invitations import (
    InviteToGame,
    PendingRecipients,
    cancel_recipient_selection,
    inbox_button,
)
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.backend_sdk import GameState

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)

WELCOME_TEXT = (
    "Привет! Я бот «Тайный Санта». Здесь можно создать игру, пригласить участников, "
    "управлять набором и провести жеребьёвку. Полученные приглашения можно принять или отклонить. "
    "После жеребьёвки каждый участник может узнать в личке, кому он дарит.\n\n"
)
NAME_PROMPT = "Ответь на это сообщение названием игры. Чтобы отменить ввод, отправь /cancel."
GAME_UNAVAILABLE = "Игра недоступна. Открой «Мои игры» ещё раз."
READ_FAILED = "Сейчас не удалось загрузить данные. Попробуй ещё раз."
GAMES_PER_PAGE = 10
GAME_STATES = {
    GameState.REGISTRATION_OPEN: "Набор открыт",
    GameState.REGISTRATION_CLOSED: "Набор закрыт",
    GameState.DRAWN: "Жеребьёвка проведена",
}
GAME_ACTION_LABELS = {
    GameAction.JOIN: "Участвовать",
    GameAction.CLOSE: "Закрыть набор",
    GameAction.REOPEN: "Открыть набор снова",
    GameAction.DRAW: "Провести жеребьёвку",
}
GAME_ACTION_FEEDBACK = {
    GameActionStatus.APPLIED: "",
    GameActionStatus.STALE: "Кнопка устарела. Используй кнопки на актуальной карточке.",
    GameActionStatus.CONFLICT: "Действие недоступно в текущем состоянии игры.",
    GameActionStatus.NOT_ENOUGH_PARTICIPANTS: "Для жеребьёвки нужны как минимум два участника.",
    GameActionStatus.ALREADY_DRAWN: "Жеребьёвка уже проведена.",
    GameActionStatus.UNCONFIRMED: "Не удалось подтвердить действие.",
}
# An idle game does not need to keep a lock in memory.
_game_locks: WeakValueDictionary[tuple[int, UUID], asyncio.Lock] = WeakValueDictionary()


class MenuAction(StrEnum):
    CREATE = "create"
    LIST = "list"


class GamesMenu(CallbackData, prefix="game-menu"):
    action: MenuAction
    page: int = 0


class OpenGame(CallbackData, prefix="game"):
    game_id: UUID


class ChangeGame(CallbackData, prefix="g-act"):
    game_id: UUID
    action: GameAction
    version: int


@dataclass(slots=True)
class NameRequest:
    prompt_message_id: int | None = None


type PendingGameNames = dict[tuple[int, int], NameRequest]


def organizer_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Создать игру", callback_data=GamesMenu(action=MenuAction.CREATE).pack())],
            [InlineKeyboardButton(text="Мои игры", callback_data=GamesMenu(action=MenuAction.LIST).pack())],
            [inbox_button()],
        ]
    )


async def _organizer_for_action(callback: CallbackQuery) -> tuple[Message, int] | None:
    message = callback.message
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE or callback.from_user.is_bot:
        await callback.answer("Открой личный чат с ботом и отправь /start.")
        return None

    await callback.answer()
    try:
        organizer_id = await private_user_id_for(callback.from_user.id, message.chat.id)
    except RegistrationError:
        await message.answer(READ_FAILED, reply_markup=organizer_menu())
        return None
    if organizer_id is None:
        await message.answer("Чтобы открыть меню, отправь /start.")
        return None
    return message, organizer_id


async def _ask_for_name(
    message: Message,
    pending_game_names: PendingGameNames,
    dialog: tuple[int, int],
    request: NameRequest,
    feedback: str = "",
) -> None:
    request.prompt_message_id = None
    try:
        prompt = await message.answer(
            feedback + NAME_PROMPT,
            reply_markup=ForceReply(force_reply=True, input_field_placeholder="Название игры"),
        )
    except TelegramAPIError, asyncio.CancelledError:
        if pending_game_names.get(dialog) is request:
            pending_game_names.pop(dialog)
        raise
    request.prompt_message_id = prompt.message_id


@router.callback_query(GamesMenu.filter(F.action == MenuAction.CREATE))
async def ask_for_game_name(callback: CallbackQuery, pending_game_names: PendingGameNames) -> None:
    organizer = await _organizer_for_action(callback)
    if organizer is None:
        return
    message, _ = organizer
    dialog = (message.chat.id, callback.from_user.id)
    if dialog in pending_game_names:
        await message.answer("Ввод названия уже начат. Ответь на запрос названия или отправь /cancel.")
        return

    request = NameRequest()
    pending_game_names[dialog] = request
    await _ask_for_name(message, pending_game_names, dialog, request)


@router.message(Command("cancel"))
async def cancel_input(
    message: Message, pending_game_names: PendingGameNames, pending_recipients: PendingRecipients
) -> None:
    if message.from_user is None:
        return
    dialog = (message.chat.id, message.from_user.id)
    name_request = pending_game_names.pop(dialog, None)
    recipient_cancelled = await cancel_recipient_selection(message, pending_recipients, dialog)
    if name_request:
        text = "Создание игры отменено."
    elif recipient_cancelled:
        text = "Выбери действие:"
    else:
        text = "Сейчас нет незавершённого ввода названия."
    await message.answer(text, reply_markup=organizer_menu())


@router.message(F.reply_to_message)
async def receive_game_name(
    message: Message, backend_client: BackendClient, pending_game_names: PendingGameNames
) -> None:
    author, replied_to = message.from_user, message.reply_to_message
    if author is None or replied_to is None:
        return
    dialog = (message.chat.id, author.id)
    request = pending_game_names.get(dialog)
    if request is None or request.prompt_message_id != replied_to.message_id:
        sender = replied_to.from_user
        if sender and sender.is_bot and replied_to.text and replied_to.text.endswith(NAME_PROMPT):
            await message.answer("Этот запрос названия уже закрыт.", reply_markup=organizer_menu())
        return

    name = games.game_name_from_text(message.text)
    if name is None:
        feedback = f"Название должно быть текстом от 1 до {games.MAX_GAME_NAME_LENGTH} символов.\n\n"
        await _ask_for_name(message, pending_game_names, dialog, request, feedback)
        return

    # Забираем запрос до любого I/O: дубликат ответа не должен отправить второй POST.
    pending_game_names.pop(dialog)
    try:
        organizer_id = await private_user_id_for(author.id, message.chat.id)
    except RegistrationError:
        await message.answer("Не удалось начать создание игры. Попробуй ещё раз.", reply_markup=organizer_menu())
        return
    if organizer_id is None:
        await message.answer("Чтобы создать игру, отправь /start.")
        return

    try:
        game = await games.create_game(backend_client, organizer_id, name)
    except games.GameNotAvailableError:
        await message.answer("Не удалось найти организатора. Открой меню через /start.")
    except games.GameRequestRejectedError:
        await message.answer("Название не подошло. Попробуй создать игру ещё раз.", reply_markup=organizer_menu())
    except games.GamesUnavailableError:
        await message.answer(
            "Не удалось подтвердить создание игры. Открой «Мои игры» и проверь, появилась ли она в списке.",
            reply_markup=organizer_menu(),
        )
    else:
        await message.answer(
            f"Игра «{game.name}» создана. Набор открыт.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Открыть карточку", callback_data=OpenGame(game_id=game.id).pack())],
                    *organizer_menu().inline_keyboard,
                ]
            ),
        )


@router.callback_query(GamesMenu.filter(F.action == MenuAction.LIST))
async def show_games(callback: CallbackQuery, callback_data: GamesMenu, backend_client: BackendClient) -> None:
    organizer = await _organizer_for_action(callback)
    if organizer is None:
        return
    message, organizer_id = organizer
    try:
        own_games = await games.list_games(backend_client, organizer_id)
    except games.GameNotAvailableError:
        await message.answer("Не удалось найти организатора. Открой меню через /start.")
        return
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await message.answer(READ_FAILED, reply_markup=organizer_menu())
        return
    if not own_games:
        await message.answer("У тебя пока нет игр. Нажми «Создать игру», чтобы начать.", reply_markup=organizer_menu())
        return

    pages = (len(own_games) + GAMES_PER_PAGE - 1) // GAMES_PER_PAGE
    page = min(max(callback_data.page, 0), pages - 1)
    first = page * GAMES_PER_PAGE
    rows = [
        [InlineKeyboardButton(text=game.name, callback_data=OpenGame(game_id=game.id).pack())]
        for game in own_games[first : first + GAMES_PER_PAGE]
    ]
    navigation = [
        InlineKeyboardButton(text=text, callback_data=GamesMenu(action=MenuAction.LIST, page=target).pack())
        for text, target in [("← Назад", page - 1), ("Дальше →", page + 1)]
        if 0 <= target < pages
    ]
    if navigation:
        rows.append(navigation)
    rows.extend(organizer_menu().inline_keyboard)
    title = f"Мои игры · {page + 1}/{pages}" if pages > 1 else "Мои игры"
    await message.answer(title, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(OpenGame.filter())
async def show_game_card(callback: CallbackQuery, callback_data: OpenGame, backend_client: BackendClient) -> None:
    organizer = await _organizer_for_action(callback)
    if organizer is None:
        return
    message, organizer_id = organizer
    game_id = callback_data.game_id
    async with _game_locks.setdefault((organizer_id, game_id), asyncio.Lock()):
        await _show_game_card(message, backend_client, organizer_id, game_id, callback.from_user.id)


async def _show_game_card(
    message: Message, backend: BackendClient, organizer_id: int, game_id: UUID, telegram_user_id: int
) -> None:
    try:
        card = await games.get_game_card(backend, organizer_id, game_id)
    except games.GameNotAvailableError:
        await message.answer(GAME_UNAVAILABLE, reply_markup=organizer_menu())
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await message.answer(READ_FAILED, reply_markup=organizer_menu())
    else:
        await _send_game_card(message, card, telegram_user_id)


@router.callback_query(ChangeGame.filter())
async def change_game(callback: CallbackQuery, callback_data: ChangeGame, backend_client: BackendClient) -> None:
    organizer = await _organizer_for_action(callback)
    if organizer is None:
        return
    message, organizer_id = organizer
    game_id = callback_data.game_id

    async with _game_locks.setdefault((organizer_id, game_id), asyncio.Lock()):
        try:
            result = await games.apply_game_action(
                backend_client, organizer_id, game_id, callback_data.action, callback_data.version
            )
        except games.GameNotAvailableError:
            await message.answer(GAME_UNAVAILABLE, reply_markup=organizer_menu())
            return
        except games.GameRequestRejectedError, games.GamesUnavailableError:
            await _send_card_retry(message, game_id)
            return

        feedback = GAME_ACTION_FEEDBACK[result.status]
        if result.card is None:
            await _send_card_retry(message, game_id, feedback)
            return
        if (
            result.status == GameActionStatus.CONFLICT
            and callback_data.action == GameAction.DRAW
            and result.card.game.state == GameState.REGISTRATION_OPEN
        ):
            feedback = "Чтобы провести жеребьёвку, сначала закрой набор."
        await _send_game_card(message, result.card, callback.from_user.id, feedback)


async def _send_card_retry(message: Message, game_id: UUID, feedback: str = "") -> None:
    button = InlineKeyboardButton(text="Открыть карточку", callback_data=OpenGame(game_id=game_id).pack())
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[button]])
    text = f"{feedback}\n\n{READ_FAILED}" if feedback else READ_FAILED
    await message.answer(text, reply_markup=keyboard)


async def _send_game_card(message: Message, card: games.GameCard, telegram_user_id: int, feedback: str = "") -> None:
    text = f"Игра «{card.game.name}»\n{GAME_STATES[card.game.state]}\nУчастников: {card.participants_count}"
    if card.organizer_participates:
        text += "\nТы в числе участников."
    if feedback:
        text = f"{feedback}\n\n{text}"

    rows = []
    actions = []
    if card.game.state == GameState.REGISTRATION_OPEN:
        invite = InviteToGame(game_id=card.game.id).pack()
        rows.append([InlineKeyboardButton(text="Пригласить", callback_data=invite)])
        if not card.organizer_participates:
            actions.append(GameAction.JOIN)
        actions.append(GameAction.CLOSE)
    elif card.game.state == GameState.REGISTRATION_CLOSED:
        actions.extend((GameAction.REOPEN, GameAction.DRAW))

    version = games.game_version(card.game)
    rows.extend(
        [
            InlineKeyboardButton(
                text=GAME_ACTION_LABELS[action],
                callback_data=ChangeGame(game_id=card.game.id, action=action, version=version).pack(),
            )
        ]
        for action in actions
    )
    if card.organizer_participates:
        rows.append([draw_result_button(card.game.id, telegram_user_id)])
    rows.extend(organizer_menu().inline_keyboard)
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith(("game-menu:", "game:", "g-act:")))
async def stale_game_action(callback: CallbackQuery) -> None:
    await callback.answer("Кнопка устарела. Открой меню через /start.", show_alert=True)
