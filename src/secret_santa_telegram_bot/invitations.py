from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from json import JSONDecodeError
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from secret_santa_telegram_bot import participations
from secret_santa_telegram_bot.registration import telegram_login
from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import (
    DefaultApi,
    InvitationCardResponse,
    InvitationCreateRequest,
    InvitationResponse,
    InvitationState,
)
from secret_santa_telegram_bot.repositories.postgres import telegram_users


class InvitationAction(StrEnum):
    ACCEPT = "accept"
    DECLINE = "decline"


class InvitationsUnavailableError(RuntimeError):
    """The result of the backend request is unknown."""


class InvitationNotFoundError(RuntimeError):
    """The invitation, game or acting user could not be found."""


class InvitationConflictError(RuntimeError):
    """The current state does not allow the operation."""


class RegistrationClosedError(InvitationConflictError):
    """The game is no longer accepting participants."""


class InvitationParticipationEndedError(RuntimeError):
    """The invitation was accepted earlier, but the recipient is no longer in the roster."""


@dataclass(frozen=True, slots=True)
class CreatedInvitation:
    invitation_id: UUID
    recipient_chat_id: int | None


async def create_invitation(
    backend: BackendClient, organizer_id: int, game_id: UUID, recipient_telegram_id: int
) -> CreatedInvitation:
    request = InvitationCreateRequest(login=telegram_login(recipient_telegram_id))
    invitation = await _call(backend, lambda api: api.create_game_invitation(organizer_id, game_id, request))
    if invitation.game_id != game_id or invitation.state != InvitationState.PENDING:
        raise InvitationsUnavailableError

    try:
        link = await telegram_users.get_by_telegram_user_id(recipient_telegram_id)
    except SQLAlchemyError:
        # A delivery lookup cannot undo an invitation already stored by the backend.
        link = None
    return CreatedInvitation(invitation.id, link.private_chat_id if link else None)


async def list_invitations(backend: BackendClient, user_id: int) -> list[InvitationCardResponse]:
    return await _call(backend, lambda api: api.list_user_invitations(user_id))


async def respond_to_invitation(
    backend: BackendClient, user_id: int, invitation_id: UUID, action: InvitationAction
) -> InvitationResponse:
    if action == InvitationAction.ACCEPT:
        invitation = await _call(backend, lambda api: api.accept_game_invitation(user_id, invitation_id))
        expected = InvitationState.ACCEPTED
    else:
        invitation = await _call(backend, lambda api: api.decline_game_invitation(user_id, invitation_id))
        expected = InvitationState.DECLINED

    if invitation.id != invitation_id or invitation.state != expected:
        raise InvitationsUnavailableError
    if expected == InvitationState.ACCEPTED:
        try:
            cards = await participations.list_participations(backend, user_id)
        except participations.ParticipationsUnavailableError:
            raise InvitationsUnavailableError from None
        if all(card.game_id != invitation.game_id for card in cards):
            raise InvitationParticipationEndedError
    return invitation


async def _call[T](backend: BackendClient, operation: Callable[[DefaultApi], Awaitable[T]]) -> T:
    try:
        result = await backend.call(operation)
    except BackendResponseError as error:
        if error.status == 404:
            raise InvitationNotFoundError from None
        if error.status == 409:
            if getattr(error.data, "detail", None) == "Game state does not allow this operation":
                raise RegistrationClosedError from None
            raise InvitationConflictError from None
        raise InvitationsUnavailableError from None
    except BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise InvitationsUnavailableError from None

    if result is None:
        raise InvitationsUnavailableError
    return result
