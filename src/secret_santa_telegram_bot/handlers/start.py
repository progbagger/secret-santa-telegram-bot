import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.deep_linking import create_start_link

from secret_santa_telegram_bot.handlers.games import PendingGameNames
from secret_santa_telegram_bot.handlers.invitations import PendingRecipients, cancel_recipient_selection
from secret_santa_telegram_bot.handlers.menu import (
    MAIN_MENU_LABEL,
    WELCOME_TEXT,
    clear_prompt_keyboard,
    main_menu,
    main_menu_keyboard,
)
from secret_santa_telegram_bot.registration import RegistrationError, ensure_registered
from secret_santa_telegram_bot.repositories.backend import BackendClient

logger = logging.getLogger(__name__)
router = Router()


@router.message(CommandStart())
async def start(
    message: Message,
    bot: Bot,
    backend_client: BackendClient,
    pending_game_names: PendingGameNames,
    pending_recipients: PendingRecipients,
) -> None:
    if message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        link = await create_start_link(bot, "register")
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть личный чат", url=link)]])
        await message.answer("Чтобы начать, откройте личный чат с ботом.", reply_markup=keyboard)
        return

    user = message.from_user
    if message.chat.type != ChatType.PRIVATE or user is None or user.is_bot:
        return

    restored_keyboard = await _close_inputs(message, pending_game_names, pending_recipients, (message.chat.id, user.id))
    try:
        await ensure_registered(backend_client, user.id, message.chat.id, user.username)
    except RegistrationError as error:
        logger.warning("Не удалось открыть главное меню: %s", error)
        await message.answer("Сейчас не удалось открыть меню. Попробуйте отправить /start ещё раз.")
        return

    if not restored_keyboard:
        await message.answer(
            "Кнопка «Главное меню» всегда доступна под полем ввода.", reply_markup=main_menu_keyboard()
        )
    await message.answer(WELCOME_TEXT, reply_markup=main_menu())


def _menu_button_opens_menu(
    message: Message, pending_game_names: PendingGameNames, pending_recipients: PendingRecipients
) -> bool:
    if message.from_user is None or message.from_user.is_bot:
        return False
    dialog = (message.chat.id, message.from_user.id)
    # During name entry, the same text must be confirmed as a potential game name.
    return dialog not in pending_game_names or dialog in pending_recipients.requests


@router.message(F.chat.type == ChatType.PRIVATE, F.text == MAIN_MENU_LABEL, _menu_button_opens_menu)
async def open_menu_from_keyboard(
    message: Message, pending_game_names: PendingGameNames, pending_recipients: PendingRecipients
) -> None:
    if message.from_user is None:
        return
    await _close_inputs(message, pending_game_names, pending_recipients, (message.chat.id, message.from_user.id))
    await message.answer(WELCOME_TEXT, reply_markup=main_menu())


async def _close_inputs(
    message: Message,
    pending_game_names: PendingGameNames,
    pending_recipients: PendingRecipients,
    dialog: tuple[int, int],
) -> bool:
    if request := pending_game_names.pop(dialog, None):
        await clear_prompt_keyboard(message, request.prompt_message_id)
    return await cancel_recipient_selection(message, pending_recipients, dialog)
