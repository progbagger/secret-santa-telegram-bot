import asyncio
from dataclasses import dataclass
from uuid import UUID
from weakref import WeakValueDictionary

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update

from secret_santa_telegram_bot import games
from secret_santa_telegram_bot.games import GameAction, GameActionStatus
from secret_santa_telegram_bot.handlers.draw_results import draw_result_button
from secret_santa_telegram_bot.handlers.invitations import (
    InviteToGame,
    PendingRecipients,
    cancel_recipient_selection,
)
from secret_santa_telegram_bot.handlers.menu import (
    MAIN_MENU_LABEL,
    WELCOME_TEXT,
    GamesMenu,
    MainMenu,
    MenuAction,
    OpenGame,
    back_markup,
    back_to,
    clear_prompt_keyboard,
    edit_screen,
    main_menu,
    page_menu,
    parent_callback,
)
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.backend_sdk import GameState

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)

NAME_PROMPT = "Отправь название игры. Чтобы отменить ввод, нажми «Назад» или отправь /cancel."
GAME_UNAVAILABLE = "Игра недоступна. Открой «Мои игры» ещё раз."
READ_FAILED = "Сейчас не удалось загрузить данные. Попробуй ещё раз."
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


class ChangeGame(CallbackData, prefix="g-act"):
    game_id: UUID
    action: GameAction
    version: int


class CloseNamePrompt(CallbackData, prefix="close-name"):
    pass


class ConfirmMenuGameName(CallbackData, prefix="confirm-menu-game-name"):
    pass


class AskToLeave(CallbackData, prefix="leave"):
    game_id: UUID
    owner_telegram_id: int
    organizer_card: bool


@dataclass(slots=True)
class NameRequest:
    prompt_message_id: int
    opened_at_update_id: int
    processing: bool = False
    confirming_menu_name: bool = False


type PendingGameNames = dict[tuple[int, int], NameRequest]


async def _organizer_for_action(
    callback: CallbackQuery, pending_recipients: PendingRecipients, *, defer_answer: bool = False
) -> tuple[Message, int] | None:
    message = callback.message
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE or callback.from_user.is_bot:
        await callback.answer("Открой личный чат с ботом и отправь /start.")
        return None

    if not defer_answer:
        await callback.answer()
    try:
        organizer_id = await private_user_id_for(callback.from_user.id, message.chat.id)
    except RegistrationError:
        feedback = READ_FAILED
    else:
        if organizer_id is not None:
            await cancel_recipient_selection(message, pending_recipients, (message.chat.id, callback.from_user.id))
            return message, organizer_id
        feedback = "Чтобы открыть меню, отправь /start."

    if defer_answer:
        await callback.answer()
    await edit_screen(message, feedback, back_markup(MainMenu()))
    return None


@router.callback_query(MainMenu.filter())
async def show_main_menu(callback: CallbackQuery, pending_recipients: PendingRecipients) -> None:
    organizer = await _organizer_for_action(callback, pending_recipients)
    if organizer is not None:
        message, _ = organizer
        await edit_screen(message, WELCOME_TEXT, main_menu())


@router.callback_query(GamesMenu.filter(F.action == MenuAction.CREATE))
async def ask_for_game_name(
    callback: CallbackQuery,
    pending_game_names: PendingGameNames,
    pending_recipients: PendingRecipients,
    event_update: Update,
) -> None:
    organizer = await _organizer_for_action(callback, pending_recipients)
    if organizer is None:
        return
    message, _ = organizer
    dialog = (message.chat.id, callback.from_user.id)
    if dialog in pending_game_names:
        return

    if not message.reply_markup or not any(
        button.callback_data == callback.data for row in message.reply_markup.inline_keyboard for button in row
    ):
        return

    request = NameRequest(message.message_id, event_update.update_id)
    pending_game_names[dialog] = request
    edited = False
    try:
        edited = await edit_screen(message, NAME_PROMPT, back_markup(CloseNamePrompt()))
    finally:
        if not edited and pending_game_names.get(dialog) is request:
            pending_game_names.pop(dialog)


@router.callback_query(CloseNamePrompt.filter())
async def close_game_name_prompt(
    callback: CallbackQuery, pending_game_names: PendingGameNames, pending_recipients: PendingRecipients
) -> None:
    organizer = await _organizer_for_action(callback, pending_recipients)
    if organizer is None:
        return
    message, _ = organizer
    dialog = (message.chat.id, callback.from_user.id)
    request = pending_game_names.get(dialog)
    if request is None or request.prompt_message_id != message.message_id or request.processing:
        return
    pending_game_names.pop(dialog)
    await edit_screen(message, WELCOME_TEXT, main_menu())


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
        await clear_prompt_keyboard(message, name_request.prompt_message_id)
        text = "Создание игры отменено."
    elif recipient_cancelled:
        text = "Выбери действие:"
    else:
        text = "Сейчас нет незавершённого ввода названия."
    await message.answer(text, reply_markup=main_menu())


@router.message()
async def receive_game_name(
    message: Message, backend_client: BackendClient, pending_game_names: PendingGameNames, event_update: Update
) -> None:
    author = message.from_user
    if author is None or (message.text and message.text.startswith("/")):
        return
    dialog = (message.chat.id, author.id)
    request = pending_game_names.get(dialog)
    if (
        request is None
        or request.processing
        or event_update.update_id <= request.opened_at_update_id
        or message.message_id <= request.prompt_message_id
    ):
        return

    name = games.game_name_from_text(message.text)
    if name is None:
        feedback = f"Название должно быть текстом от 1 до {games.MAX_GAME_NAME_LENGTH} символов.\n\n"
        await _replace_name_prompt(
            message, pending_game_names, dialog, request, feedback + NAME_PROMPT, back_markup(CloseNamePrompt())
        )
    elif name == MAIN_MENU_LABEL:
        if request.confirming_menu_name:
            return
        confirm = InlineKeyboardButton(text="Создать игру", callback_data=ConfirmMenuGameName().pack())
        cancel = InlineKeyboardButton(text="В главное меню", callback_data=CloseNamePrompt().pack())
        await _replace_name_prompt(
            message,
            pending_game_names,
            dialog,
            request,
            f"Бот ждёт название игры. Создать игру с названием «{MAIN_MENU_LABEL}» или вернуться в меню?",
            InlineKeyboardMarkup(inline_keyboard=[[confirm], [cancel]]),
            confirming_menu_name=True,
        )
    else:
        await _finish_game_name(message, backend_client, pending_game_names, dialog, request, name)


async def _replace_name_prompt(
    message: Message,
    pending_game_names: PendingGameNames,
    dialog: tuple[int, int],
    request: NameRequest,
    text: str,
    keyboard: InlineKeyboardMarkup,
    *,
    confirming_menu_name: bool = False,
) -> None:
    request.processing = True
    try:
        prompt = await message.answer(text, reply_markup=keyboard)
    finally:
        request.processing = False

    if pending_game_names.get(dialog) is not request:
        await clear_prompt_keyboard(message, prompt.message_id)
        return
    old_prompt_id = request.prompt_message_id
    request.prompt_message_id = prompt.message_id
    request.confirming_menu_name = confirming_menu_name
    await clear_prompt_keyboard(message, old_prompt_id)


@router.callback_query(ConfirmMenuGameName.filter())
async def confirm_menu_game_name(
    callback: CallbackQuery,
    backend_client: BackendClient,
    pending_game_names: PendingGameNames,
    pending_recipients: PendingRecipients,
) -> None:
    organizer = await _organizer_for_action(callback, pending_recipients)
    if organizer is None:
        return
    message, _ = organizer
    dialog = (message.chat.id, callback.from_user.id)
    request = pending_game_names.get(dialog)
    if (
        request is None
        or request.prompt_message_id != message.message_id
        or request.processing
        or not request.confirming_menu_name
    ):
        return
    await _finish_game_name(message, backend_client, pending_game_names, dialog, request, MAIN_MENU_LABEL)


async def _finish_game_name(
    message: Message,
    backend: BackendClient,
    pending_game_names: PendingGameNames,
    dialog: tuple[int, int],
    request: NameRequest,
    name: str,
) -> None:
    # Claim the request before awaiting I/O, including when creation is confirmed by a callback.
    request.processing = True
    try:
        text, keyboard = await _create_named_game(backend, dialog[1], dialog[0], name)
        if pending_game_names.get(dialog) is request:
            await message.answer(text, reply_markup=keyboard)
    finally:
        if pending_game_names.get(dialog) is request:
            pending_game_names.pop(dialog)
            await clear_prompt_keyboard(message, request.prompt_message_id)


async def _create_named_game(
    backend: BackendClient, telegram_user_id: int, chat_id: int, name: str
) -> tuple[str, InlineKeyboardMarkup]:
    keyboard = main_menu()
    try:
        organizer_id = await private_user_id_for(telegram_user_id, chat_id)
    except RegistrationError:
        return "Не удалось начать создание игры. Попробуй ещё раз.", keyboard
    if organizer_id is None:
        return "Чтобы создать игру, отправь /start.", keyboard

    try:
        game = await games.create_game(backend, organizer_id, name)
    except games.GameNotAvailableError:
        return "Не удалось найти организатора. Открой меню через /start.", keyboard
    except games.GameRequestRejectedError:
        return "Название не подошло. Попробуй создать игру ещё раз.", keyboard
    except games.GamesUnavailableError:
        return "Не удалось подтвердить создание игры. Открой «Мои игры» и проверь, появилась ли она в списке.", keyboard
    keyboard.inline_keyboard.insert(
        0, [InlineKeyboardButton(text="Открыть карточку", callback_data=OpenGame(game_id=game.id, page=-1).pack())]
    )
    return f"Игра «{game.name}» создана. Набор открыт.", keyboard


@router.callback_query(GamesMenu.filter(F.action == MenuAction.LIST))
async def show_games(
    callback: CallbackQuery,
    callback_data: GamesMenu,
    backend_client: BackendClient,
    pending_recipients: PendingRecipients,
) -> None:
    organizer = await _organizer_for_action(callback, pending_recipients)
    if organizer is None:
        return
    message, organizer_id = organizer
    try:
        own_games = await games.list_games(backend_client, organizer_id)
    except games.GameNotAvailableError:
        await edit_screen(message, "Не удалось найти организатора. Открой меню через /start.", back_markup(MainMenu()))
        return
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await edit_screen(message, READ_FAILED, back_markup(MainMenu()))
        return
    if not own_games:
        keyboard = InlineKeyboardMarkup(inline_keyboard=[main_menu().inline_keyboard[0], [back_to(MainMenu())]])
        await edit_screen(message, "У тебя пока нет игр. Нажми «Создать игру», чтобы начать.", keyboard)
        return

    title, keyboard = page_menu(
        "Мои игры",
        own_games,
        callback_data.page,
        lambda game, page: InlineKeyboardButton(
            text=game.name, callback_data=OpenGame(game_id=game.id, page=page).pack()
        ),
        lambda page: GamesMenu(action=MenuAction.LIST, page=page),
        MainMenu(),
    )
    await edit_screen(message, title, keyboard)


@router.callback_query(OpenGame.filter())
async def show_game_card(
    callback: CallbackQuery,
    callback_data: OpenGame,
    backend_client: BackendClient,
    pending_recipients: PendingRecipients,
) -> None:
    organizer = await _organizer_for_action(callback, pending_recipients)
    if organizer is None:
        return
    message, organizer_id = organizer
    game_id = callback_data.game_id
    parent = MainMenu() if callback_data.page == -1 else GamesMenu(action=MenuAction.LIST, page=callback_data.page)
    async with game_lock(organizer_id, game_id):
        await render_game_card(message, backend_client, organizer_id, game_id, callback.from_user.id, parent)


async def render_game_card(
    message: Message,
    backend: BackendClient,
    organizer_id: int,
    game_id: UUID,
    telegram_user_id: int,
    parent: GamesMenu | MainMenu,
    feedback: str = "",
) -> None:
    try:
        card = await games.get_game_card(backend, organizer_id, game_id)
    except games.GameNotAvailableError:
        text = f"{feedback}\n\n{GAME_UNAVAILABLE}" if feedback else GAME_UNAVAILABLE
        await edit_screen(message, text, back_markup(parent))
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await _send_card_retry(message, game_id, parent, feedback)
    else:
        await _send_game_card(message, card, telegram_user_id, parent, feedback)


@router.callback_query(ChangeGame.filter())
async def change_game(
    callback: CallbackQuery,
    callback_data: ChangeGame,
    backend_client: BackendClient,
    pending_recipients: PendingRecipients,
) -> None:
    is_draw = callback_data.action == GameAction.DRAW
    organizer = await _organizer_for_action(callback, pending_recipients, defer_answer=is_draw)
    if organizer is None:
        return
    message, organizer_id = organizer
    game_id = callback_data.game_id
    parent = parent_callback(message, GamesMenu) or parent_callback(message, MainMenu)
    if parent is None:
        parent = GamesMenu(action=MenuAction.LIST)

    async with game_lock(organizer_id, game_id):
        try:
            result = await games.apply_game_action(
                backend_client, organizer_id, game_id, callback_data.action, callback_data.version
            )
        except (games.GameNotAvailableError, games.GameRequestRejectedError, games.GamesUnavailableError) as error:
            if is_draw:
                await callback.answer()
            if isinstance(error, games.GameNotAvailableError):
                await edit_screen(message, GAME_UNAVAILABLE, back_markup(parent))
            else:
                await _send_card_retry(message, game_id, parent)
            return

        feedback = GAME_ACTION_FEEDBACK[result.status]
        if is_draw:
            if result.status == GameActionStatus.NOT_ENOUGH_PARTICIPANTS:
                await callback.answer(feedback, show_alert=True)
                return
            await callback.answer()
        if result.card is None:
            await _send_card_retry(message, game_id, parent, feedback)
            return
        if (
            result.status == GameActionStatus.CONFLICT
            and is_draw
            and result.card.game.state == GameState.REGISTRATION_OPEN
        ):
            feedback = "Чтобы провести жеребьёвку, сначала закрой набор."
        await _send_game_card(message, result.card, callback.from_user.id, parent, feedback)


async def _send_card_retry(message: Message, game_id: UUID, parent: GamesMenu | MainMenu, feedback: str = "") -> None:
    page = parent.page if isinstance(parent, GamesMenu) else -1
    button = InlineKeyboardButton(text="Открыть карточку", callback_data=OpenGame(game_id=game_id, page=page).pack())
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[button], [back_to(parent)]])
    text = f"{feedback}\n\n{READ_FAILED}" if feedback else READ_FAILED
    await edit_screen(message, text, keyboard)


async def _send_game_card(
    message: Message, card: games.GameCard, telegram_user_id: int, parent: GamesMenu | MainMenu, feedback: str = ""
) -> None:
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
        if card.game.state != GameState.DRAWN:
            leave = AskToLeave(game_id=card.game.id, owner_telegram_id=telegram_user_id, organizer_card=True)
            rows.append([InlineKeyboardButton(text="Выйти из состава", callback_data=leave.pack())])
    rows.append([back_to(parent)])
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    await edit_screen(message, text, keyboard)


def game_lock(user_id: int, game_id: UUID) -> asyncio.Lock:
    return _game_locks.setdefault((user_id, game_id), asyncio.Lock())


@router.callback_query(F.data.startswith(("game-menu:", "game:", "g-act:")))
async def stale_game_action(callback: CallbackQuery) -> None:
    await callback.answer("Кнопка устарела. Открой меню через /start.", show_alert=True)
