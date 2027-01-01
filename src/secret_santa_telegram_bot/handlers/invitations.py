import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from itertools import count
from secrets import randbelow
from typing import Any, Self
from uuid import UUID
from weakref import WeakValueDictionary

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestUsers,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    TelegramObject,
)
from aiogram.utils.deep_linking import create_start_link

from secret_santa_telegram_bot import games, invitations
from secret_santa_telegram_bot.handlers.draw_results import draw_result_button
from secret_santa_telegram_bot.handlers.menu import (
    GamesMenu,
    InvitationsInbox,
    MainMenu,
    MenuAction,
    OpenGame,
    back_markup,
    back_to,
    edit_screen,
    page_menu,
    parent_callback,
)
from secret_santa_telegram_bot.invitations import MAX_RECIPIENTS, CreatedInvitation, InvitationAction, InvitationBatch
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.backend_sdk import GameState, InvitationCardResponse, InvitationState

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)

INVITATION_NOT_FOUND = "Приглашение недоступно."
READ_FAILED = "Сейчас не удалось загрузить данные. Попробуй ещё раз."
_REQUEST_ID_LIMIT = 2**31 - 1
_request_ids = count(randbelow(_REQUEST_ID_LIMIT))
_OTHER_COMMAND = Command(re.compile(r"(?!start$|cancel$)[A-Za-z0-9_]{1,32}$"))


class InviteToGame(CallbackData, prefix="game-invite"):
    game_id: UUID


class OpenInvitation(CallbackData, prefix="invitation"):
    invitation_id: UUID
    page: int = 0

    @classmethod
    def unpack(cls, value: str) -> Self:
        return super().unpack(f"{value}:0" if value.count(":") == 1 else value)


class AnswerInvitation(CallbackData, prefix="invite-answer"):
    invitation_id: UUID
    action: InvitationAction


@dataclass(frozen=True, slots=True)
class RecipientRequest:
    request_id: int
    game_id: UUID
    game_name: str
    screen_message_id: int
    keyboard_message_id: int
    received_messages: set[int] = field(default_factory=set)

    def claim(self, message_id: int) -> bool:
        if message_id <= self.keyboard_message_id or message_id in self.received_messages:
            return False
        self.received_messages.add(message_id)
        return True


type Dialog = tuple[int, int]


class PendingRecipients:
    def __init__(self) -> None:
        self.requests: dict[Dialog, RecipientRequest] = {}
        self._locks: WeakValueDictionary[Dialog, asyncio.Lock] = WeakValueDictionary()

    def lock(self, dialog: Dialog) -> asyncio.Lock:
        return self._locks.setdefault(dialog, asyncio.Lock())

    async def close(self, message: Message, dialog: Dialog) -> bool:
        if self.requests.pop(dialog, None) is None:
            return False
        await message.answer("Выбор получателей завершён.", reply_markup=ReplyKeyboardRemove())
        return True


async def cancel_recipient_selection(message: Message, pending_recipients: PendingRecipients, dialog: Dialog) -> bool:
    async with pending_recipients.lock(dialog):
        return await pending_recipients.close(message, dialog)


async def close_picker_on_command(
    handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]], event: TelegramObject, data: dict[str, Any]
) -> Any:
    if (
        isinstance(event, Message)
        and event.chat.type == ChatType.PRIVATE
        and event.from_user
        and not event.from_user.is_bot
        and (event.text or event.caption or "").lstrip().startswith("/")
    ):
        pending: PendingRecipients = data["pending_recipients"]
        dialog = (event.chat.id, event.from_user.id)
        # /start and /cancel already close the picker in their handlers.
        if await _OTHER_COMMAND(event, data["bot"]):
            await cancel_recipient_selection(event, pending, dialog)
    return await handler(event, data)


def _answer_keyboard(invitation_id: UUID, parent: InvitationsInbox) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=text, callback_data=AnswerInvitation(invitation_id=invitation_id, action=action).pack()
            )
            for text, action in [("Вступить", InvitationAction.ACCEPT), ("Отказаться", InvitationAction.DECLINE)]
        ]
    ]
    rows.append([back_to(parent)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _invitation_text(game_name: str) -> str:
    return f"Приглашение в игру «{game_name}»."


async def _private_action(callback: CallbackQuery) -> tuple[Message, int] | None:
    message = callback.message
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE or callback.from_user.is_bot:
        await callback.answer("Открой личный чат с ботом и отправь /start.")
        return None

    try:
        user_id = await private_user_id_for(callback.from_user.id, message.chat.id)
    except RegistrationError:
        await callback.answer(READ_FAILED, show_alert=True)
        return None
    if user_id is None:
        await callback.answer("Чтобы открыть меню, отправь /start.", show_alert=True)
        return None
    return message, user_id


@router.callback_query(InviteToGame.filter())
async def ask_for_recipient(
    callback: CallbackQuery,
    callback_data: InviteToGame,
    backend_client: BackendClient,
    pending_recipients: PendingRecipients,
) -> None:
    actor = await _private_action(callback)
    if actor is None:
        return
    await callback.answer()
    message, organizer_id = actor
    dialog = (message.chat.id, callback.from_user.id)
    async with pending_recipients.lock(dialog):
        await _show_recipient_picker(
            message, backend_client, pending_recipients, dialog, organizer_id, callback_data.game_id
        )


async def _show_recipient_picker(
    message: Message,
    backend: BackendClient,
    pending: PendingRecipients,
    dialog: Dialog,
    organizer_id: int,
    game_id: UUID,
) -> None:
    parent = parent_callback(message, GamesMenu) or parent_callback(message, MainMenu)
    if parent is None:
        parent = GamesMenu(action=MenuAction.LIST)
    page = parent.page if isinstance(parent, GamesMenu) else -1
    back = back_markup(OpenGame(game_id=game_id, page=page))

    try:
        game = await games.get_game(backend, organizer_id, game_id)
    except games.GameNotAvailableError:
        await pending.close(message, dialog)
        await edit_screen(message, "Игра недоступна. Открой «Мои игры» ещё раз.", back_markup(parent))
        return
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await edit_screen(message, READ_FAILED, message.reply_markup or back)
        return
    if game.state != GameState.REGISTRATION_OPEN:
        await pending.close(message, dialog)
        await edit_screen(message, "Набор закрыт. Сейчас нельзя пригласить участника.", back)
        return

    active = pending.requests.get(dialog)
    if active and active.game_id == game.id and active.screen_message_id == message.message_id:
        return
    if not await edit_screen(
        message,
        f"Приглашения в игру «{game.name}»\nВыбирай до {MAX_RECIPIENTS} человек за раз. "
        "Можно отправить список @username и @123456789 через пробелы, переносы строк или запятые. "
        "Чтобы выйти, нажми «Назад» или отправь команду бота.",
        back,
    ):
        return

    request_id = next(_request_ids) % _REQUEST_ID_LIMIT + 1
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="Выбрать получателя",
                    request_users=KeyboardButtonRequestUsers(
                        request_id=request_id, user_is_bot=False, max_quantity=MAX_RECIPIENTS
                    ),
                )
            ]
        ],
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )
    try:
        prompt = await message.answer(
            "Кнопка «Выбрать получателя» останется доступной для следующего выбора.", reply_markup=keyboard
        )
    except TelegramAPIError, asyncio.CancelledError:
        pending.requests.pop(dialog, None)
        raise
    pending.requests[dialog] = RecipientRequest(request_id, game.id, game.name, message.message_id, prompt.message_id)


@router.message(F.users_shared)
async def receive_recipient(
    message: Message, bot: Bot, backend_client: BackendClient, pending_recipients: PendingRecipients
) -> None:
    user, selection = message.from_user, message.users_shared
    if user is None or selection is None:
        return
    dialog = (message.chat.id, user.id)
    async with pending_recipients.lock(dialog):
        request = pending_recipients.requests.get(dialog)
        if request is None or request.request_id != selection.request_id:
            await message.answer(
                "Этот запрос выбора уже закрыт. Открой карточку игры, чтобы пригласить участников.",
                reply_markup=ReplyKeyboardRemove() if request is None else None,
            )
            return
        if not request.claim(message.message_id):
            return

    recipient_ids = [recipient.user_id for recipient in selection.users]
    if not 1 <= len(recipient_ids) <= MAX_RECIPIENTS or any(user_id <= 0 for user_id in recipient_ids):
        await message.answer(f"Выбери от 1 до {MAX_RECIPIENTS} получателей.")
        return
    await _process_recipients(message, bot, backend_client, pending_recipients, dialog, request, recipient_ids)


def _waiting_for_recipients(message: Message, pending_recipients: PendingRecipients) -> bool:
    return message.from_user is not None and (message.chat.id, message.from_user.id) in pending_recipients.requests


@router.message(F.text.lstrip().startswith("@"), _waiting_for_recipients)
async def receive_recipient_list(
    message: Message, bot: Bot, backend_client: BackendClient, pending_recipients: PendingRecipients
) -> None:
    if message.from_user is None or message.text is None:
        return
    dialog = (message.chat.id, message.from_user.id)
    async with pending_recipients.lock(dialog):
        request = pending_recipients.requests.get(dialog)
        if request is None or not request.claim(message.message_id):
            return

    references = invitations.parse_recipient_list(message.text)
    if references is None:
        await message.answer(
            f"Отправь до {MAX_RECIPIENTS} получателей в формате @username или @123456789, "
            "разделяя их пробелами, переносами строк или запятыми."
        )
        return
    await _process_recipients(message, bot, backend_client, pending_recipients, dialog, request, references)


async def _process_recipients(
    message: Message,
    bot: Bot,
    backend: BackendClient,
    pending: PendingRecipients,
    dialog: Dialog,
    request: RecipientRequest,
    references: Sequence[int | str],
) -> None:
    try:
        organizer_id = await private_user_id_for(dialog[1], dialog[0])
    except RegistrationError:
        await message.answer("Не удалось открыть карточку игры. Попробуй ещё раз.")
        return
    if organizer_id is None:
        await message.answer("Чтобы пригласить участников, отправь /start.")
        return

    async def verify_username(chat_id: int, username: str) -> bool:
        try:
            chat = await bot.get_chat(chat_id)
        except TelegramAPIError:
            return False
        return (
            chat.type == ChatType.PRIVATE
            and chat.id == chat_id
            and chat.username is not None
            and chat.username.lower() == username
        )

    recipient_ids, unresolved = await invitations.resolve_recipients(references, verify_username)
    if pending.requests.get(dialog) is not request:
        return

    async def deliver(invitation: CreatedInvitation) -> bool:
        if invitation.recipient_chat_id is None:
            return False
        try:
            await bot.send_message(
                invitation.recipient_chat_id,
                _invitation_text(request.game_name),
                reply_markup=_answer_keyboard(invitation.invitation_id, InvitationsInbox()),
            )
        except TelegramAPIError:
            return False
        return True

    batch = await invitations.invite_recipients(backend, organizer_id, request.game_id, recipient_ids, deliver)
    await message.answer(await _invitation_summary(bot, request.game_name, batch, unresolved))


async def _invitation_summary(bot: Bot, game_name: str, batch: InvitationBatch, unresolved: int) -> str:
    text = (
        f"Приглашения в игру «{game_name}»\n"
        f"Доставлено: {batch.delivered}.\n"
        f"Сохранено без доставки: {batch.saved_without_delivery}.\n"
        f"Не удалось создать или подтвердить: {batch.unconfirmed}."
    )
    if batch.registration_closed:
        text += "\nНабор закрыт. Новые приглашения сейчас создать нельзя."
    if unresolved:
        text += (
            f"\nНе удалось подтвердить ник: {unresolved}. Выбери получателей системной кнопкой или укажи числовой @ID."
        )
    if batch.saved_without_delivery:
        text += "\n\nПосле запуска бота получатели найдут приглашения в разделе «Приглашения»."
        try:
            link = await create_start_link(bot, "register")
        except TelegramAPIError:
            return text
        text += f"\nПередай получателям ссылку: {link}"
    return text


def _inbox_page(cards: list[InvitationCardResponse], page: int) -> tuple[str, InlineKeyboardMarkup]:
    if not cards:
        return "У тебя нет ожидающих приглашений.", back_markup(MainMenu())

    return page_menu(
        "Приглашения",
        cards,
        page,
        lambda card, active_page: InlineKeyboardButton(
            text=card.game_name,
            callback_data=OpenInvitation(invitation_id=card.id, page=active_page).pack(),
        ),
        lambda active_page: InvitationsInbox(page=active_page),
        MainMenu(),
    )


async def _show_inbox(
    message: Message,
    backend: BackendClient,
    user_id: int,
    *,
    page: int = 0,
) -> None:
    try:
        cards = await invitations.list_invitations(backend, user_id)
    except invitations.InvitationNotFoundError:
        text, keyboard = "Не удалось найти пользователя. Открой меню через /start.", back_markup(MainMenu())
    except invitations.InvitationsUnavailableError:
        text, keyboard = READ_FAILED, back_markup(MainMenu())
    else:
        text, keyboard = _inbox_page(cards, page)

    await edit_screen(message, text, keyboard)


@router.callback_query(InvitationsInbox.filter())
async def show_invitations(
    callback: CallbackQuery,
    callback_data: InvitationsInbox,
    backend_client: BackendClient,
    pending_recipients: PendingRecipients,
) -> None:
    actor = await _private_action(callback)
    if actor is not None:
        await callback.answer()
        message, user_id = actor
        await cancel_recipient_selection(message, pending_recipients, (message.chat.id, callback.from_user.id))
        await _show_inbox(message, backend_client, user_id, page=callback_data.page)


@router.callback_query(OpenInvitation.filter())
async def show_invitation(
    callback: CallbackQuery, callback_data: OpenInvitation, backend_client: BackendClient
) -> None:
    actor = await _private_action(callback)
    if actor is None:
        return
    await callback.answer()
    message, user_id = actor
    parent = InvitationsInbox(page=callback_data.page)

    try:
        cards = await invitations.list_invitations(backend_client, user_id)
    except invitations.InvitationNotFoundError:
        await edit_screen(message, INVITATION_NOT_FOUND, back_markup(parent))
        return
    except invitations.InvitationsUnavailableError:
        await edit_screen(message, READ_FAILED, back_markup(parent))
        return
    card = next((candidate for candidate in cards if candidate.id == callback_data.invitation_id), None)
    if card is None:
        await edit_screen(message, INVITATION_NOT_FOUND, back_markup(parent))
        return
    await edit_screen(message, _invitation_text(card.game_name), _answer_keyboard(card.id, parent))


@router.callback_query(AnswerInvitation.filter())
async def answer_invitation(
    callback: CallbackQuery, callback_data: AnswerInvitation, backend_client: BackendClient
) -> None:
    actor = await _private_action(callback)
    if actor is None:
        return
    message, user_id = actor
    parent = parent_callback(message, InvitationsInbox) or InvitationsInbox()
    keyboard = back_markup(parent)

    try:
        invitation = await invitations.respond_to_invitation(
            backend_client, user_id, callback_data.invitation_id, callback_data.action
        )
    except invitations.InvitationNotFoundError:
        await callback.answer(INVITATION_NOT_FOUND, show_alert=True)
        return
    except invitations.RegistrationClosedError:
        await callback.answer("Набор закрыт. Сейчас вступить в игру нельзя.", show_alert=True)
        return
    except invitations.InvitationConflictError:
        await callback.answer("Приглашение уже закрыто. Изменить ответ нельзя.", show_alert=True)
        return
    except invitations.InvitationParticipationEndedError:
        await callback.answer()
        await edit_screen(message, "Это приглашение уже принято, но тебя больше нет в составе игры.", keyboard)
        return
    except invitations.InvitationsUnavailableError:
        await callback.answer("Не удалось подтвердить ответ. Попробуй снова нажать ту же кнопку.", show_alert=True)
        return

    text = "Приглашение отклонено."
    if invitation.state == InvitationState.ACCEPTED:
        text = "Ты вступил в игру."
        keyboard.inline_keyboard.insert(0, [draw_result_button(invitation.game_id, callback.from_user.id)])
    if message.text and message.text.startswith("Приглашение в игру «"):
        text = f"{message.text}\n\n{text}"
    elif message.text and message.text.endswith(f"\n\n{text}"):
        text = message.text

    await callback.answer()
    await edit_screen(message, text, keyboard)


@router.callback_query(F.data.startswith(("game-invite:", "invitations:", "invitation:", "invite-answer:")))
async def stale_invitation_action(callback: CallbackQuery) -> None:
    await callback.answer("Кнопка устарела. Открой меню через /start.", show_alert=True)
