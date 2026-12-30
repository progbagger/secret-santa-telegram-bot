import logging
from uuid import UUID

from aiogram import Bot, F, Router, html
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message, ReplyParameters

from secret_santa_telegram_bot import draw_results
from secret_santa_telegram_bot.draw_results import DrawRecipient
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient

logger = logging.getLogger(__name__)
router = Router()

RESULT_NOT_FOUND = "Результат по этой игре недоступен."
RESULT_PENDING = "Жеребьёвка ещё не проведена. Открой результат после жеребьёвки."
RETRY_RESULT = "Сейчас не удалось загрузить результат. Попробуй нажать «Кому я дарю?» ещё раз."
PROFILE_UNAVAILABLE = (
    "Жеребьёвка проведена, но сейчас не удалось показать получателя в Telegram. Попробуй открыть результат позже."
)


class OpenDrawResult(CallbackData, prefix="draw-result"):
    game_id: UUID
    owner_telegram_id: int


def draw_result_button(game_id: UUID, owner_telegram_id: int) -> InlineKeyboardButton:
    data = OpenDrawResult(game_id=game_id, owner_telegram_id=owner_telegram_id)
    return InlineKeyboardButton(text="Кому я дарю?", callback_data=data.pack())


@router.callback_query(OpenDrawResult.filter())
async def show_draw_result(
    callback: CallbackQuery, callback_data: OpenDrawResult, bot: Bot, backend_client: BackendClient
) -> None:
    message, user = callback.message, callback.from_user
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE or user.is_bot:
        await callback.answer("Открой личный чат с ботом и отправь /start.")
        return
    if user.id != callback_data.owner_telegram_id:
        await callback.answer(RESULT_NOT_FOUND)
        return

    try:
        user_id = await private_user_id_for(user.id, message.chat.id)
    except RegistrationError:
        await callback.answer(RETRY_RESULT, show_alert=True)
        return
    if user_id is None:
        await callback.answer("Чтобы открыть результат, отправь /start в личном чате с ботом.", show_alert=True)
        return

    try:
        recipient = await draw_results.get_draw_recipient(backend_client, user_id, callback_data.game_id)
    except draw_results.DrawResultNotFoundError:
        await callback.answer(RESULT_NOT_FOUND, show_alert=True)
    except draw_results.DrawPendingError:
        await callback.answer(RESULT_PENDING, show_alert=True)
    except draw_results.DrawResultUnavailableError:
        await callback.answer(RETRY_RESULT, show_alert=True)
    else:
        await _show_recipient(callback, message, bot, recipient)


async def _show_recipient(callback: CallbackQuery, message: Message, bot: Bot, recipient: DrawRecipient | None) -> None:
    name = await _recipient_name(bot, recipient) if recipient is not None else None
    if recipient is None or name is None:
        await callback.answer(PROFILE_UNAVAILABLE, show_alert=True)
        return

    await callback.answer()
    profile = html.link(html.quote(name), f"tg://user?id={recipient.telegram_user_id}")
    try:
        await message.answer(
            f"Ты даришь: {profile}",
            parse_mode=ParseMode.HTML,
            protect_content=True,
            reply_parameters=ReplyParameters(message_id=message.message_id, allow_sending_without_reply=True),
        )
    except TelegramAPIError as error:
        logger.warning("Не удалось отправить личный результат (%s)", type(error).__name__)


async def _recipient_name(bot: Bot, recipient: DrawRecipient) -> str | None:
    try:
        chat = await bot.get_chat(recipient.private_chat_id)
    except TelegramAPIError:
        return None
    if chat.type != ChatType.PRIVATE or chat.id != recipient.private_chat_id:
        return None

    name = " ".join(part for part in (chat.first_name, chat.last_name) if part).strip()
    if name:
        return name
    return f"@{chat.username}" if chat.username else None


@router.callback_query(F.data.startswith("draw-result:"))
async def stale_draw_result(callback: CallbackQuery) -> None:
    await callback.answer("Кнопка устарела. Открой карточку игры ещё раз.", show_alert=True)
