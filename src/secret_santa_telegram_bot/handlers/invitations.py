import asyncio
from dataclasses import dataclass
from itertools import count
from secrets import randbelow
from typing import Self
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
)
from aiogram.utils.deep_linking import create_start_link

from secret_santa_telegram_bot import games, invitations
from secret_santa_telegram_bot.handlers.draw_results import draw_result_button
from secret_santa_telegram_bot.handlers.menu import (
    GamesMenu,
    InvitationsInbox,
    MainMenu,
    MenuAction,
    back_markup,
    back_to,
    edit_screen,
    page_menu,
    parent_callback,
)
from secret_santa_telegram_bot.invitations import InvitationAction
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.backend_sdk import GameState, InvitationCardResponse, InvitationState

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)

INVITATION_NOT_FOUND = "Приглашение недоступно."
READ_FAILED = "Сейчас не удалось загрузить данные. Попробуй ещё раз."
_REQUEST_ID_LIMIT = 2**31 - 1
_request_ids = count(randbelow(_REQUEST_ID_LIMIT))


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


type PendingRecipients = dict[tuple[int, int], RecipientRequest]


async def cancel_recipient_selection(
    message: Message, pending_recipients: PendingRecipients, dialog: tuple[int, int]
) -> bool:
    if pending_recipients.pop(dialog, None) is None:
        return False
    await message.answer("Выбор получателя отменён.", reply_markup=ReplyKeyboardRemove())
    return True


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
    parent = parent_callback(message, GamesMenu) or GamesMenu(action=MenuAction.LIST)
    dialog = (message.chat.id, callback.from_user.id)
    if dialog in pending_recipients:
        return

    try:
        game = await games.get_game(backend_client, organizer_id, callback_data.game_id)
    except games.GameNotAvailableError:
        await edit_screen(message, "Игра недоступна. Открой «Мои игры» ещё раз.", back_markup(parent))
        return
    except games.GameRequestRejectedError, games.GamesUnavailableError:
        await edit_screen(message, READ_FAILED, message.reply_markup or back_markup(parent))
        return
    if game.state != GameState.REGISTRATION_OPEN:
        await edit_screen(message, "Набор закрыт. Сейчас нельзя пригласить участника.", back_markup(parent))
        return

    if dialog in pending_recipients:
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
                reply_markup=_answer_keyboard(created.invitation_id, InvitationsInbox()),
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
    callback: CallbackQuery, callback_data: InvitationsInbox, backend_client: BackendClient
) -> None:
    actor = await _private_action(callback)
    if actor is not None:
        await callback.answer()
        message, user_id = actor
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
