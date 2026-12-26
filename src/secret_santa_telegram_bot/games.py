from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from json import JSONDecodeError
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import DefaultApi, GameCreateRequest, GameResponse
from secret_santa_telegram_bot.repositories.postgres import telegram_users

MAX_GAME_NAME_LENGTH = 120


class GamesUnavailableError(RuntimeError):
    """The outcome of a backend request could not be established."""


class GameNotAvailableError(RuntimeError):
    """The requested game or organizer is not available."""


class GameRequestRejectedError(RuntimeError):
    """The backend rejected the input before creating a game."""


@dataclass(frozen=True, slots=True)
class GameCard:
    game: GameResponse
    participants_count: int
    organizer_participates: bool


async def organizer_id_for(telegram_user_id: int, private_chat_id: int) -> int | None:
    try:
        link = await telegram_users.get_by_telegram_user_id(telegram_user_id)
    except SQLAlchemyError:
        raise GamesUnavailableError from None
    if link is None or link.private_chat_id != private_chat_id:
        return None
    return link.backend_user_id


def game_name_from_text(text: str | None) -> str | None:
    name = text.strip() if text else ""
    return name if 1 <= len(name) <= MAX_GAME_NAME_LENGTH else None


async def create_game(backend: BackendClient, organizer_id: int, name: str) -> GameResponse:
    request = GameCreateRequest(name=name)
    return await _call(backend, lambda api: api.create_game(organizer_id, request))


async def list_games(backend: BackendClient, organizer_id: int) -> list[GameResponse]:
    return await _call(backend, lambda api: api.list_games(organizer_id))


async def get_game_card(backend: BackendClient, organizer_id: int, game_id: UUID) -> GameCard:
    game = await _call(backend, lambda api: api.get_game(organizer_id, game_id))
    participants = await _call(backend, lambda api: api.list_game_participants(organizer_id, game_id))
    return GameCard(game, len(participants), any(participant.user_id == organizer_id for participant in participants))


async def _call[T](backend: BackendClient, operation: Callable[[DefaultApi], Awaitable[T]]) -> T:
    try:
        return await backend.call(operation)
    except BackendResponseError as error:
        if error.status == 404:
            raise GameNotAvailableError from None
        if error.status == 422:
            raise GameRequestRejectedError from None
        raise GamesUnavailableError from None
    except BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise GamesUnavailableError from None
