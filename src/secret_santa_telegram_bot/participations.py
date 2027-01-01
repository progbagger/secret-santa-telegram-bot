from enum import Enum, auto
from http import HTTPStatus
from json import JSONDecodeError
from uuid import UUID

from pydantic import ValidationError

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import ParticipationCardResponse


class ParticipationsUnavailableError(RuntimeError):
    """The user's current participations could not be loaded."""


class LeaveStatus(Enum):
    LEFT = auto()
    NOT_PARTICIPATING = auto()
    ALREADY_DRAWN = auto()
    UNCONFIRMED = auto()


async def list_participations(backend: BackendClient, user_id: int) -> list[ParticipationCardResponse]:
    try:
        cards = await backend.call(lambda api: api.list_user_participations(user_id))
    except BackendResponseError, BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise ParticipationsUnavailableError from None
    if cards is None:
        raise ParticipationsUnavailableError
    return cards


async def leave_participation(backend: BackendClient, user_id: int, game_id: UUID) -> LeaveStatus:
    try:
        response = await backend.call(lambda api: api.leave_game_participation_with_http_info(user_id, game_id))
    except BackendResponseError as error:
        if error.status == 404 and getattr(error.data, "detail", None) == "Game or participant not found":
            return LeaveStatus.NOT_PARTICIPATING
        if error.status == 409:
            return LeaveStatus.ALREADY_DRAWN
    except BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        pass
    else:
        if response.status_code == HTTPStatus.NO_CONTENT:
            return LeaveStatus.LEFT

    # A transport error may have occurred after the server committed the exit.
    try:
        cards = await list_participations(backend, user_id)
    except ParticipationsUnavailableError:
        return LeaveStatus.UNCONFIRMED
    if all(card.game_id != game_id for card in cards):
        return LeaveStatus.NOT_PARTICIPATING
    return LeaveStatus.UNCONFIRMED
