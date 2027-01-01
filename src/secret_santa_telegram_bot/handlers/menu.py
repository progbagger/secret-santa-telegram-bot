import logging
from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import Self
from uuid import UUID

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup

logger = logging.getLogger(__name__)
MENU_ROWS = 8
BACK = "Назад"
MAIN_MENU_LABEL = "Главное меню"
WELCOME_TEXT = (
    "Привет! Я бот «Тайный Санта». Здесь можно создать игру, пригласить участников, "
    "управлять набором и провести жеребьёвку. Полученные приглашения можно принять или отклонить. "
    "После жеребьёвки каждый участник может узнать в личке, кому он дарит.\n\n"
)


class MainMenu(CallbackData, prefix="main-menu"):
    pass


class MenuAction(StrEnum):
    CREATE = "create"
    LIST = "list"


class GamesMenu(CallbackData, prefix="game-menu"):
    action: MenuAction
    page: int = 0


class OpenGame(CallbackData, prefix="game"):
    game_id: UUID
    page: int = 0

    @classmethod
    def unpack(cls, value: str) -> Self:
        # Cards sent before pagination carried only the game UUID.
        return super().unpack(f"{value}:0" if value.count(":") == 1 else value)


class InvitationsInbox(CallbackData, prefix="invitations"):
    page: int = 0


class ParticipationsMenu(CallbackData, prefix="participations"):
    page: int = 0


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Создать игру", callback_data=GamesMenu(action=MenuAction.CREATE).pack())],
            [InlineKeyboardButton(text="Мои игры", callback_data=GamesMenu(action=MenuAction.LIST).pack())],
            [InlineKeyboardButton(text="Приглашения", callback_data=InvitationsInbox().pack())],
            [InlineKeyboardButton(text="Моё участие", callback_data=ParticipationsMenu().pack())],
        ]
    )


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=MAIN_MENU_LABEL)]],
        resize_keyboard=True,
        is_persistent=True,
    )


def back_to(data: CallbackData) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=BACK, callback_data=data.pack())


def back_markup(data: CallbackData) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[back_to(data)]])


def parent_callback[T: CallbackData](message: Message, callback_type: type[T]) -> T | None:
    markup = message.reply_markup
    if markup and markup.inline_keyboard and markup.inline_keyboard[-1]:
        button = markup.inline_keyboard[-1][0]
        if button.text == BACK and button.callback_data:
            try:
                return callback_type.unpack(button.callback_data)
            except TypeError, ValueError:
                pass
    return None


def page_menu[T](
    title: str,
    items: Sequence[T],
    page: int,
    item_button: Callable[[T, int], InlineKeyboardButton],
    page_callback: Callable[[int], CallbackData],
    parent: CallbackData,
    *,
    fixed_rows: Sequence[Sequence[InlineKeyboardButton]] = (),
) -> tuple[str, InlineKeyboardMarkup]:
    # Reserve one row for Back and, when there is more than one page, one for the arrows.
    capacity = MENU_ROWS - len(fixed_rows) - 1
    if len(items) > capacity:
        capacity -= 1
    pages = max(1, (len(items) + capacity - 1) // capacity)
    page = min(max(page, 0), pages - 1)
    start = page * capacity
    rows = [[item_button(item, page)] for item in items[start : start + capacity]]
    arrows = [
        InlineKeyboardButton(text=label, callback_data=page_callback(target).pack())
        for label, target in (("<", page - 1), (">", page + 1))
        if 0 <= target < pages
    ]
    if arrows:
        rows.append(arrows)
        title = f"{title} · {page + 1}/{pages}"
    rows.extend(list(row) for row in fixed_rows)
    rows.append([back_to(parent)])
    return title, InlineKeyboardMarkup(inline_keyboard=rows)


async def edit_screen(message: Message, text: str, markup: InlineKeyboardMarkup) -> bool:
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as error:
        if "message is not modified" in error.message:
            return True
        logger.warning("Не удалось обновить меню (%s)", type(error).__name__)
        return False
    except TelegramAPIError as error:
        logger.warning("Не удалось обновить меню (%s)", type(error).__name__)
        return False
    return True


async def clear_prompt_keyboard(message: Message, prompt_id: int) -> None:
    if message.bot is None:
        return
    try:
        await message.bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=prompt_id)
    except TelegramAPIError:
        # A stale Back button is also checked against the current prompt in the callback handler.
        return
