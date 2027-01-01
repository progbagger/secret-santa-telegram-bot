import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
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

MAX_RECIPIENTS = 10
_MAX_TELEGRAM_USER_ID = 2**52 - 1
_RECIPIENT_REFERENCE = re.compile(r"@([A-Za-z0-9_]{1,32})")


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


@dataclass(frozen=True, slots=True)
class InvitationBatch:
    delivered: int
    saved_without_delivery: int
    unconfirmed: int
    registration_closed: bool = False


class _InvitationOutcome(StrEnum):
    DELIVERED = "delivered"
    SAVED_WITHOUT_DELIVERY = "saved_without_delivery"
    UNCONFIRMED = "unconfirmed"
    REGISTRATION_CLOSED = "registration_closed"


def parse_recipient_list(text: str) -> list[int | str] | None:
    items = re.findall(r"[^\s,]+", text)
    if not 1 <= len(items) <= MAX_RECIPIENTS:
        return None

    references: list[int | str] = []
    for item in items:
        match = _RECIPIENT_REFERENCE.fullmatch(item)
        if match is None:
            return None
        token = match[1]
        if token.isdigit():
            user_id = int(token)
            if not 0 < user_id <= _MAX_TELEGRAM_USER_ID:
                return None
            references.append(user_id)
        else:
            references.append(token.lower())
    return references


async def resolve_recipients(
    references: Sequence[int | str], verify_username: Callable[[int, str], Awaitable[bool]]
) -> tuple[list[int], int]:
    async def resolve(reference: int | str) -> int | None:
        if isinstance(reference, int):
            return reference
        try:
            links = await telegram_users.find_by_username(reference)
        except SQLAlchemyError:
            return None

        verified = [
            link.telegram_user_id
            for link in links
            if link.private_chat_id is not None and await verify_username(link.private_chat_id, reference)
        ]
        return verified[0] if len(verified) == 1 else None

    resolved = await asyncio.gather(*(resolve(reference) for reference in dict.fromkeys(references)))
    return [user_id for user_id in resolved if user_id is not None], resolved.count(None)


async def invite_recipients(
    backend: BackendClient,
    organizer_id: int,
    game_id: UUID,
    recipient_ids: Sequence[int],
    deliver: Callable[[CreatedInvitation], Awaitable[bool]],
) -> InvitationBatch:
    async def invite(recipient_id: int) -> _InvitationOutcome:
        try:
            created = await create_invitation(backend, organizer_id, game_id, recipient_id)
        except RegistrationClosedError:
            return _InvitationOutcome.REGISTRATION_CLOSED
        except InvitationConflictError, InvitationNotFoundError, InvitationsUnavailableError:
            return _InvitationOutcome.UNCONFIRMED
        if created.recipient_chat_id is not None and await deliver(created):
            return _InvitationOutcome.DELIVERED
        return _InvitationOutcome.SAVED_WITHOUT_DELIVERY

    outcomes = await asyncio.gather(*(invite(recipient_id) for recipient_id in dict.fromkeys(recipient_ids)))
    delivered = outcomes.count(_InvitationOutcome.DELIVERED)
    saved = outcomes.count(_InvitationOutcome.SAVED_WITHOUT_DELIVERY)
    return InvitationBatch(
        delivered, saved, len(outcomes) - delivered - saved, _InvitationOutcome.REGISTRATION_CLOSED in outcomes
    )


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
