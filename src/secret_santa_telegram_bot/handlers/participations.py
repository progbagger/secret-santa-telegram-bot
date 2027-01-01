from dataclasses import dataclass
from uuid import UUID, uuid4

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from secret_santa_telegram_bot import participations
from secret_santa_telegram_bot.handlers.draw_results import draw_result_button
from secret_santa_telegram_bot.handlers.games import GAME_STATES, READ_FAILED, AskToLeave, game_lock, render_game_card
from secret_santa_telegram_bot.handlers.menu import (
    GamesMenu,
    MainMenu,
    MenuAction,
    ParticipationsMenu,
    back_markup,
    back_to,
    edit_screen,
    page_menu,
    parent_callback,
)
from secret_santa_telegram_bot.participations import LeaveStatus, ParticipationsUnavailableError
from secret_santa_telegram_bot.registration import RegistrationError, private_user_id_for
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.backend_sdk import GameState, ParticipationCardResponse

router = Router()
STALE_BUTTON = "Кнопка устарела. Открой карточку игры ещё раз через /start."
LEAVE_FEEDBACK = {
    LeaveStatus.LEFT: "Ты вышел из состава игры.",
    LeaveStatus.NOT_PARTICIPATING: "Тебя больше нет в составе игры.",
    LeaveStatus.ALREADY_DRAWN: "Жеребьёвка уже проведена. Выйти из состава нельзя.",
    LeaveStatus.UNCONFIRMED: "Не удалось подтвердить выход. Проверь состав игры и при необходимости попробуй ещё раз.",
}


class OpenParticipation(CallbackData, prefix="participation"):
    game_id: UUID
    page: int


class LeaveChoice(CallbackData, prefix="leave-choice"):
    prompt_id: UUID
    confirm: bool


type LeaveParent = ParticipationsMenu | GamesMenu | MainMenu


@dataclass(frozen=True, slots=True)
class LeavePrompt:
    id: UUID
    message_id: int
    game_id: UUID
    parent: LeaveParent


type PendingLeaves = dict[int, LeavePrompt]


async def _private_actor(callback: CallbackQuery, *, owner_id: int | None = None) -> tuple[Message, int] | None:
    message, user = callback.message, callback.from_user
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE or user.is_bot:
        await callback.answer("Открой личный чат с ботом и отправь /start.")
        return None
    if owner_id is not None and owner_id != user.id:
        await callback.answer(STALE_BUTTON, show_alert=True)
        return None

    try:
        user_id = await private_user_id_for(user.id, message.chat.id)
    except RegistrationError:
        await callback.answer(READ_FAILED, show_alert=True)
        return None
    if user_id is None:
        await callback.answer("Чтобы открыть меню, отправь /start.", show_alert=True)
        return None
    return message, user_id


def _participations_page(
    cards: list[ParticipationCardResponse], parent: ParticipationsMenu
) -> tuple[str, InlineKeyboardMarkup]:
    if not cards:
        return "У тебя нет активных участий в играх.", back_markup(MainMenu())

    return page_menu(
        "Моё участие",
        cards,
        parent.page,
        lambda card, page: InlineKeyboardButton(
            text=card.game_name, callback_data=OpenParticipation(game_id=card.game_id, page=page).pack()
        ),
        lambda page: ParticipationsMenu(page=page),
        MainMenu(),
    )


async def _render_participations(
    message: Message,
    backend: BackendClient,
    user_id: int,
    telegram_user_id: int,
    parent: ParticipationsMenu,
    *,
    game_id: UUID | None = None,
    feedback: str = "",
) -> None:
    try:
        cards = await participations.list_participations(backend, user_id)
    except ParticipationsUnavailableError:
        text, keyboard = READ_FAILED, back_markup(parent)
    else:
        card = next((candidate for candidate in cards if candidate.game_id == game_id), None)
        if card is None:
            text, keyboard = _participations_page(cards, parent)
            if game_id is not None and not feedback:
                feedback = "Участие в этой игре недоступно."
        else:
            text = f"Игра «{card.game_name}»\n{GAME_STATES[card.state]}"
            rows = [[draw_result_button(card.game_id, telegram_user_id)]]
            if card.state != GameState.DRAWN:
                leave = AskToLeave(game_id=card.game_id, owner_telegram_id=telegram_user_id, organizer_card=False)
                rows.append([InlineKeyboardButton(text="Покинуть игру", callback_data=leave.pack())])
            rows.append([back_to(parent)])
            keyboard = InlineKeyboardMarkup(inline_keyboard=rows)

    await edit_screen(message, f"{feedback}\n\n{text}" if feedback else text, keyboard)


@router.callback_query(ParticipationsMenu.filter())
async def show_participations(
    callback: CallbackQuery, callback_data: ParticipationsMenu, backend_client: BackendClient
) -> None:
    actor = await _private_actor(callback)
    if actor is None:
        return
    await callback.answer()
    message, user_id = actor
    await _render_participations(message, backend_client, user_id, callback.from_user.id, callback_data)


@router.callback_query(OpenParticipation.filter())
async def show_participation(
    callback: CallbackQuery, callback_data: OpenParticipation, backend_client: BackendClient
) -> None:
    actor = await _private_actor(callback)
    if actor is None:
        return
    await callback.answer()
    message, user_id = actor
    await _render_participations(
        message,
        backend_client,
        user_id,
        callback.from_user.id,
        ParticipationsMenu(page=callback_data.page),
        game_id=callback_data.game_id,
    )


@router.callback_query(AskToLeave.filter())
async def ask_to_leave(
    callback: CallbackQuery, callback_data: AskToLeave, backend_client: BackendClient, pending_leaves: PendingLeaves
) -> None:
    telegram_user_id = callback.from_user.id
    actor = await _private_actor(callback, owner_id=callback_data.owner_telegram_id)
    if actor is None:
        return
    message, user_id = actor
    if not message.reply_markup or not any(
        button.callback_data == callback.data for row in message.reply_markup.inline_keyboard for button in row
    ):
        await callback.answer(STALE_BUTTON, show_alert=True)
        return

    parent: LeaveParent
    if callback_data.organizer_card:
        parent = (
            parent_callback(message, GamesMenu)
            or parent_callback(message, MainMenu)
            or GamesMenu(action=MenuAction.LIST)
        )
    else:
        parent = parent_callback(message, ParticipationsMenu) or ParticipationsMenu()
    game_id = callback_data.game_id

    async with game_lock(user_id, game_id):
        existing = pending_leaves.get(telegram_user_id)
        if existing is not None and existing.message_id == message.message_id:
            await callback.answer(STALE_BUTTON, show_alert=True)
            return
        try:
            cards = await participations.list_participations(backend_client, user_id)
        except ParticipationsUnavailableError:
            await callback.answer(READ_FAILED, show_alert=True)
            return
        card = next((candidate for candidate in cards if candidate.game_id == game_id), None)
        await callback.answer()
        if card is None or card.state == GameState.DRAWN:
            status = LeaveStatus.NOT_PARTICIPATING if card is None else LeaveStatus.ALREADY_DRAWN
            await _render_after_choice(
                message, backend_client, user_id, telegram_user_id, game_id, parent, LEAVE_FEEDBACK[status]
            )
            return

        prompt = LeavePrompt(uuid4(), message.message_id, game_id, parent)
        confirm = LeaveChoice(prompt_id=prompt.id, confirm=True)
        cancel = LeaveChoice(prompt_id=prompt.id, confirm=False)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Подтвердить выход", callback_data=confirm.pack())],
                [back_to(cancel)],
            ]
        )
        pending_leaves[telegram_user_id] = prompt
        edited = False
        try:
            edited = await edit_screen(message, f"Выйти из состава игры «{card.game_name}»?", keyboard)
        finally:
            if not edited and pending_leaves.get(telegram_user_id) is prompt:
                pending_leaves.pop(telegram_user_id)


@router.callback_query(LeaveChoice.filter())
async def choose_whether_to_leave(
    callback: CallbackQuery, callback_data: LeaveChoice, backend_client: BackendClient, pending_leaves: PendingLeaves
) -> None:
    actor = await _private_actor(callback)
    if actor is None:
        return
    message, user_id = actor
    telegram_user_id = callback.from_user.id
    prompt = pending_leaves.get(telegram_user_id)
    if prompt is None or prompt.id != callback_data.prompt_id or prompt.message_id != message.message_id:
        await callback.answer(STALE_BUTTON, show_alert=True)
        return

    async with game_lock(user_id, prompt.game_id):
        if pending_leaves.get(telegram_user_id) is not prompt:
            await callback.answer(STALE_BUTTON, show_alert=True)
            return
        # Claim the prompt before acknowledging it so a second confirmation cannot repeat an exit.
        pending_leaves.pop(telegram_user_id)
        await callback.answer()
        feedback = ""
        if callback_data.confirm:
            status = await participations.leave_participation(backend_client, user_id, prompt.game_id)
            feedback = LEAVE_FEEDBACK[status]
        await _render_after_choice(
            message, backend_client, user_id, telegram_user_id, prompt.game_id, prompt.parent, feedback
        )


async def _render_after_choice(
    message: Message,
    backend: BackendClient,
    user_id: int,
    telegram_user_id: int,
    game_id: UUID,
    parent: LeaveParent,
    feedback: str,
) -> None:
    if isinstance(parent, ParticipationsMenu):
        await _render_participations(
            message, backend, user_id, telegram_user_id, parent, game_id=game_id, feedback=feedback
        )
    else:
        await render_game_card(message, backend, user_id, game_id, telegram_user_id, parent, feedback)


@router.callback_query(F.data.startswith(("participations:", "participation:", "leave:", "leave-choice:")))
async def stale_participation_action(callback: CallbackQuery) -> None:
    await callback.answer(STALE_BUTTON, show_alert=True)
