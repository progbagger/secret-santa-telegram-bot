from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum, StrEnum, auto
from json import JSONDecodeError
from uuid import UUID

from pydantic import ValidationError

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import DefaultApi, GameCreateRequest, GameResponse, GameState

MAX_GAME_NAME_LENGTH = 120
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


class GamesUnavailableError(RuntimeError):
    """The outcome of a backend request could not be established."""


class GameNotAvailableError(RuntimeError):
    """The requested game or organizer is not available."""


class GameRequestRejectedError(RuntimeError):
    """The backend rejected the operation."""


class GameConflictError(GameRequestRejectedError):
    """The current game state prevents the operation."""


class NotEnoughParticipantsError(GameConflictError):
    """The backend did not have enough participants for the draw."""


class GameAction(StrEnum):
    JOIN = "join"
    CLOSE = "close"
    REOPEN = "reopen"
    DRAW = "draw"


class GameActionStatus(Enum):
    APPLIED = auto()
    STALE = auto()
    CONFLICT = auto()
    NOT_ENOUGH_PARTICIPANTS = auto()
    ALREADY_DRAWN = auto()
    UNCONFIRMED = auto()


@dataclass(frozen=True, slots=True)
class GameCard:
    game: GameResponse
    participants_count: int
    organizer_participates: bool


@dataclass(frozen=True, slots=True)
class GameActionResult:
    status: GameActionStatus
    card: GameCard | None


def game_version(game: GameResponse) -> int:
    updated_at = game.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    return (updated_at - _EPOCH) // _MICROSECOND


def game_name_from_text(text: str | None) -> str | None:
    name = text.strip() if text else ""
    return name if 1 <= len(name) <= MAX_GAME_NAME_LENGTH else None


async def create_game(backend: BackendClient, organizer_id: int, name: str) -> GameResponse:
    request = GameCreateRequest(name=name)
    return await _call(backend, lambda api: api.create_game(organizer_id, request))


async def list_games(backend: BackendClient, organizer_id: int) -> list[GameResponse]:
    return await _call(backend, lambda api: api.list_games(organizer_id))


async def get_game(backend: BackendClient, organizer_id: int, game_id: UUID) -> GameResponse:
    return await _call(backend, lambda api: api.get_game(organizer_id, game_id))


async def get_game_card(backend: BackendClient, organizer_id: int, game_id: UUID) -> GameCard:
    game = await get_game(backend, organizer_id, game_id)
    participants = await _call(backend, lambda api: api.list_game_participants(organizer_id, game_id))
    return GameCard(game, len(participants), any(participant.user_id == organizer_id for participant in participants))


async def apply_game_action(
    backend: BackendClient, organizer_id: int, game_id: UUID, action: GameAction, version: int
) -> GameActionResult:
    current = await get_game(backend, organizer_id, game_id)
    if action == GameAction.DRAW and current.state == GameState.DRAWN:
        status = GameActionStatus.ALREADY_DRAWN
    elif game_version(current) != version:
        status = GameActionStatus.STALE
    else:
        try:
            await _change_game(backend, organizer_id, game_id, action)
        except NotEnoughParticipantsError:
            return GameActionResult(GameActionStatus.NOT_ENOUGH_PARTICIPANTS, None)
        except GameConflictError:
            status = GameActionStatus.CONFLICT
        except GamesUnavailableError:
            status = GameActionStatus.UNCONFIRMED
        else:
            status = GameActionStatus.APPLIED

    try:
        card = await get_game_card(backend, organizer_id, game_id)
    except GameRequestRejectedError, GamesUnavailableError:
        card = None

    return GameActionResult(status, card)


async def _change_game(backend: BackendClient, organizer_id: int, game_id: UUID, action: GameAction) -> None:
    match action:
        case GameAction.JOIN:
            await _call(backend, lambda api: api.add_game_participant(organizer_id, game_id, organizer_id))
        case GameAction.CLOSE:
            await _call(backend, lambda api: api.close_game_registration(organizer_id, game_id))
        case GameAction.REOPEN:
            await _call(backend, lambda api: api.reopen_game_registration(organizer_id, game_id))
        case GameAction.DRAW:
            await _call(backend, lambda api: api.draw_game(organizer_id, game_id))


async def _call[T](backend: BackendClient, operation: Callable[[DefaultApi], Awaitable[T]]) -> T:
    try:
        return await backend.call(operation)
    except BackendResponseError as error:
        if error.status == 404:
            raise GameNotAvailableError from None
        if error.status == 409:
            if getattr(error.data, "detail", None) == "At least two participants are required":
                raise NotEnoughParticipantsError from None
            raise GameConflictError from None
        if error.status == 422:
            raise GameRequestRejectedError from None
        raise GamesUnavailableError from None
    except BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise GamesUnavailableError from None
