import asyncio
from dataclasses import dataclass
from itertools import count
from secrets import randbelow
from uuid import UUID

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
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
    ReplyParameters,
)
from aiogram.utils.deep_linking import create_start_link

from secret_santa_telegram_bot import games, invitations
from secret_santa_telegram_bot.handlers.draw_results import draw_result_button
from secret_santa_telegram_bot.invitations import InvitationAction
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.backend_sdk import GameState, InvitationCardResponse, InvitationState

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)

INVITATIONS_PER_PAGE = 10
INVITATION_NOT_FOUND = "Приглашение недоступно."
READ_FAILED = "Сейчас не удалось загрузить данные. Попробуй ещё раз."
_REQUEST_ID_LIMIT = 2**31 - 1
_request_ids = count(randbelow(_REQUEST_ID_LIMIT))


class InviteToGame(CallbackData, prefix="game-invite"):
    game_id: UUID


class InvitationsInbox(CallbackData, prefix="invitations"):
    page: int = 0


class OpenInvitation(CallbackData, prefix="invitation"):
    invitation_id: UUID


class AnswerInvitation(CallbackData, prefix="invite-answer"):
    invitation_id: UUID
    action: InvitationAction


@dataclass(frozen=True, slots=True)
class RecipientRequest:
    request_id: int
    game_id: UUID
    game_name: str


type PendingRecipients = dict[tuple[int, int], RecipientRequest]


def inbox_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="Приглашения", callback_data=InvitationsInbox().pack())


async def cancel_recipient_selection(
    message: Message, pending_recipients: PendingRecipients, dialog: tuple[int, int]
) -> bool:
    if pending_recipients.pop(dialog, None) is None:
        return False
    await message.answer("Выбор получателя отменён.", reply_markup=ReplyKeyboardRemove())
    return True


def _inbox_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[inbox_button()]])


def _answer_keyboard(invitation_id: UUID, *, show_inbox: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=text, callback_data=AnswerInvitation(invitation_id=invitation_id, action=action).pack()
            )
            for text, action in [("Вступить", InvitationAction.ACCEPT), ("Отказаться", InvitationAction.DECLINE)]
        ]
    ]
    if show_inbox:
        rows.append([inbox_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _invitation_text(game_name: str) -> str:
    return f"Приглашение в игру «{game_name}»."


async def _private_action(callback: CallbackQuery) -> tuple[Message, int] | None:
    message = callback.message
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE or callback.from_user.is_bot:
        await callback.answer("Открой личный чат с ботом и отправь /start.")
        return None

    await callback.answer()
    try:
        user_id = await private_user_id_for(callback.from_user.id, message.chat.id)
    except RegistrationError:
        await message.answer(READ_FAILED)
        return None
    if user_id is None:
        await message.answer("Чтобы открыть меню, отправь /start.")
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
    message, organizer_id = actor

    try:
        game = await games.get_game(backend_client, organizer_id, callback_data.game_id)
    except games.GameNotAvailableError:
        await message.answer("Игра недоступна. Открой «Мои игры» ещё раз.")
        return
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await message.answer(READ_FAILED)
        return
    if game.state != GameState.REGISTRATION_OPEN:
        await message.answer("Набор закрыт. Сейчас нельзя пригласить участника.")
        return

    dialog = (message.chat.id, callback.from_user.id)
    if dialog in pending_recipients:
        await message.answer("Выбери получателя на клавиатуре или отправь /cancel.")
        return

    request = RecipientRequest(next(_request_ids) % _REQUEST_ID_LIMIT + 1, game.id, game.name)
    pending_recipients[dialog] = request
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="Выбрать получателя",
                    request_users=KeyboardButtonRequestUsers(
                        request_id=request.request_id, user_is_bot=False, max_quantity=1
                    ),
                )
            ]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    try:
        await message.answer(
            f"Кого пригласить в игру «{game.name}»? Для отмены отправь /cancel.", reply_markup=keyboard
        )
    except TelegramAPIError, asyncio.CancelledError:
        if pending_recipients.get(dialog) is request:
            pending_recipients.pop(dialog)
        raise


@router.message(F.users_shared)
async def receive_recipient(
    message: Message, bot: Bot, backend_client: BackendClient, pending_recipients: PendingRecipients
) -> None:
    user, selection = message.from_user, message.users_shared
    if user is None or selection is None:
        return
    dialog = (message.chat.id, user.id)
    request = pending_recipients.get(dialog)
    if request is None or request.request_id != selection.request_id:
        await message.answer(
            "Этот запрос выбора уже закрыт. Открой карточку игры, чтобы пригласить участника.",
            reply_markup=ReplyKeyboardRemove() if request is None else None,
        )
        return
    if len(selection.users) != 1 or selection.users[0].user_id <= 0:
        await message.answer("Выбери одного получателя или отправь /cancel.")
        return

    # Забираем выбор до I/O, чтобы повторная доставка не отправила второй POST.
    pending_recipients.pop(dialog)
    text = await _create_and_deliver(bot, backend_client, user.id, message.chat.id, request, selection.users[0].user_id)
    await message.answer(text, reply_markup=ReplyKeyboardRemove() if dialog not in pending_recipients else None)


async def _create_and_deliver(
    bot: Bot,
    backend: BackendClient,
    telegram_user_id: int,
    chat_id: int,
    request: RecipientRequest,
    recipient_id: int,
) -> str:
    try:
        organizer_id = await private_user_id_for(telegram_user_id, chat_id)
    except RegistrationError:
        return "Не удалось открыть карточку игры. Попробуй ещё раз."
    if organizer_id is None:
        return "Чтобы пригласить участника, отправь /start."

    try:
        created = await invitations.create_invitation(backend, organizer_id, request.game_id, recipient_id)
    except invitations.InvitationNotFoundError:
        return "Игра недоступна. Открой «Мои игры» ещё раз."
    except invitations.InvitationConflictError:
        return "Сейчас нельзя пригласить участника. Проверь состояние набора в карточке игры."
    except invitations.InvitationsUnavailableError:
        return "Не удалось подтвердить создание приглашения."

    if created.recipient_chat_id is not None:
        try:
            await bot.send_message(
                created.recipient_chat_id,
                _invitation_text(request.game_name),
                reply_markup=_answer_keyboard(created.invitation_id),
            )
        except TelegramAPIError:
            pass
        else:
            return "Приглашение отправлено."

    link = await create_start_link(bot, "register")
    return (
        "Приглашение создано, но отправить его в личку не удалось.\n"
        f"Передай получателю ссылку: {link}\n"
        "После запуска бот покажет приглашение в разделе «Приглашения»."
    )


def _inbox_page(cards: list[InvitationCardResponse], page: int) -> tuple[str, InlineKeyboardMarkup]:
    if not cards:
        return "У тебя нет ожидающих приглашений.", _inbox_keyboard()

    pages = (len(cards) + INVITATIONS_PER_PAGE - 1) // INVITATIONS_PER_PAGE
    page = min(max(page, 0), pages - 1)
    first = page * INVITATIONS_PER_PAGE
    rows = [
        [InlineKeyboardButton(text=card.game_name, callback_data=OpenInvitation(invitation_id=card.id).pack())]
        for card in cards[first : first + INVITATIONS_PER_PAGE]
    ]
    navigation = [
        InlineKeyboardButton(text=label, callback_data=InvitationsInbox(page=target).pack())
        for label, target in [("← Назад", page - 1), ("Дальше →", page + 1)]
        if 0 <= target < pages
    ]
    if navigation:
        rows.append(navigation)
    title = f"Приглашения · {page + 1}/{pages}" if pages > 1 else "Приглашения"
    return title, InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_inbox(
    message: Message,
    backend: BackendClient,
    user_id: int,
    *,
    page: int = 0,
    feedback: str = "",
    result_button: InlineKeyboardButton | None = None,
) -> None:
    try:
        cards = await invitations.list_invitations(backend, user_id)
    except invitations.InvitationNotFoundError:
        text, keyboard = "Не удалось найти пользователя. Открой меню через /start.", _inbox_keyboard()
    except invitations.InvitationsUnavailableError:
        text, keyboard = READ_FAILED, _inbox_keyboard()
    else:
        text, keyboard = _inbox_page(cards, page)

    reply_to = None
    if result_button is not None:
        keyboard.inline_keyboard.insert(0, [result_button])
        reply_to = ReplyParameters(message_id=message.message_id, allow_sending_without_reply=True)
    await message.answer(feedback + text, reply_markup=keyboard, reply_parameters=reply_to)


@router.callback_query(InvitationsInbox.filter())
async def show_invitations(
    callback: CallbackQuery, callback_data: InvitationsInbox, backend_client: BackendClient
) -> None:
    actor = await _private_action(callback)
    if actor is not None:
        message, user_id = actor
        await _show_inbox(message, backend_client, user_id, page=callback_data.page)


@router.callback_query(OpenInvitation.filter())
async def show_invitation(
    callback: CallbackQuery, callback_data: OpenInvitation, backend_client: BackendClient
) -> None:
    actor = await _private_action(callback)
    if actor is None:
        return
    message, user_id = actor

    try:
        cards = await invitations.list_invitations(backend_client, user_id)
    except invitations.InvitationNotFoundError:
        await message.answer(INVITATION_NOT_FOUND, reply_markup=_inbox_keyboard())
        return
    except invitations.InvitationsUnavailableError:
        await message.answer(READ_FAILED, reply_markup=_inbox_keyboard())
        return
    card = next((candidate for candidate in cards if candidate.id == callback_data.invitation_id), None)
    if card is None:
        await message.answer(INVITATION_NOT_FOUND, reply_markup=_inbox_keyboard())
        return
    await message.answer(_invitation_text(card.game_name), reply_markup=_answer_keyboard(card.id, show_inbox=True))


@router.callback_query(AnswerInvitation.filter())
async def answer_invitation(
    callback: CallbackQuery, callback_data: AnswerInvitation, backend_client: BackendClient
) -> None:
    actor = await _private_action(callback)
    if actor is None:
        return
    message, user_id = actor

    try:
        invitation = await invitations.respond_to_invitation(
            backend_client, user_id, callback_data.invitation_id, callback_data.action
        )
    except invitations.InvitationNotFoundError:
        await message.answer(INVITATION_NOT_FOUND, reply_markup=_inbox_keyboard())
        return
    except invitations.RegistrationClosedError:
        text = "Набор закрыт. Сейчас вступить в игру нельзя."
    except invitations.InvitationConflictError:
        text = "Приглашение уже закрыто. Изменить ответ нельзя."
    except invitations.InvitationsUnavailableError:
        await message.answer("Не удалось подтвердить ответ. Попробуй снова нажать ту же кнопку.")
        return
    else:
        if invitation.state == InvitationState.ACCEPTED:
            await _show_inbox(
                message,
                backend_client,
                user_id,
                feedback="Ты вступил в игру.\n\n",
                result_button=draw_result_button(invitation.game_id, callback.from_user.id),
            )
            return
        text = "Приглашение отклонено."

    await _show_inbox(message, backend_client, user_id, feedback=text + "\n\n")


@router.callback_query(F.data.startswith(("game-invite:", "invitations:", "invitation:", "invite-answer:")))
async def stale_invitation_action(callback: CallbackQuery) -> None:
    await callback.answer("Кнопка устарела. Открой меню через /start.", show_alert=True)
