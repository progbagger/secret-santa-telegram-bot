import re
from dataclasses import dataclass
from json import JSONDecodeError
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.postgres import telegram_users

_TELEGRAM_LOGIN = re.compile(r"telegram:([1-9][0-9]{0,15})")
_MAX_TELEGRAM_USER_ID = 2**52 - 1


class DrawResultUnavailableError(RuntimeError):
    """The result could not be loaded."""


class DrawResultNotFoundError(RuntimeError):
    """The game or participant is not available."""


class DrawPendingError(RuntimeError):
    """The participant's game has not been drawn yet."""


@dataclass(frozen=True, slots=True)
class DrawRecipient:
    telegram_user_id: int
    private_chat_id: int


async def get_draw_recipient(backend: BackendClient, user_id: int, game_id: UUID) -> DrawRecipient | None:
    try:
        result = await backend.call(lambda api: api.get_game_draw_result(user_id, game_id))
    except BackendResponseError as error:
        if error.status == 404:
            raise DrawResultNotFoundError from None
        if error.status == 409:
            raise DrawPendingError from None
        raise DrawResultUnavailableError from None
    except BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise DrawResultUnavailableError from None

    if result is None:
        raise DrawResultUnavailableError
    login = _TELEGRAM_LOGIN.fullmatch(result.recipient_login)
    if login is None:
        return None
    telegram_user_id = int(login[1])
    if telegram_user_id > _MAX_TELEGRAM_USER_ID:
        return None

    try:
        link = await telegram_users.get_by_telegram_user_id(telegram_user_id)
    except SQLAlchemyError:
        raise DrawResultUnavailableError from None
    if link is None or link.backend_user_id != result.recipient_user_id or link.private_chat_id is None:
        return None
    return DrawRecipient(link.telegram_user_id, link.private_chat_id)
