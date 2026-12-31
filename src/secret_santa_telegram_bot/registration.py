from dataclasses import replace
from json import JSONDecodeError

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from secret_santa_telegram_bot.repositories.backend import BackendClient, BackendResponseError, BackendUnavailableError
from secret_santa_telegram_bot.repositories.backend_sdk import UserRegistrationRequest
from secret_santa_telegram_bot.repositories.postgres import telegram_users
from secret_santa_telegram_bot.repositories.postgres.telegram_users import (
    TelegramUserLink,
    TelegramUserLinkConflictError,
)


class RegistrationError(RuntimeError):
    """The bot could not confirm the user's registration."""


def telegram_login(telegram_user_id: int) -> str:
    return f"telegram:{telegram_user_id}"


async def private_user_id_for(telegram_user_id: int, private_chat_id: int) -> int | None:
    try:
        link = await telegram_users.get_by_telegram_user_id(telegram_user_id)
    except SQLAlchemyError:
        raise RegistrationError("ошибка PostgreSQL") from None
    if link is None or link.private_chat_id != private_chat_id:
        return None
    return link.backend_user_id


async def ensure_registered(
    backend: BackendClient, telegram_user_id: int, private_chat_id: int, username: str | None
) -> None:
    normalized_username = username.lower() if username else None
    try:
        link = await telegram_users.get_by_telegram_user_id(telegram_user_id)
        if link is None:
            request = UserRegistrationRequest(login=telegram_login(telegram_user_id))
            user = await backend.call(lambda api: api.register_user(request))
            if user is None or user.login != request.login:
                raise RegistrationError("неожиданный ответ API бэкенда")
            link = TelegramUserLink(telegram_user_id, user.id)

        if link.private_chat_id != private_chat_id or link.telegram_username != normalized_username:
            await telegram_users.save(
                replace(link, private_chat_id=private_chat_id, telegram_username=normalized_username)
            )
    except BackendResponseError as error:
        raise RegistrationError(f"API бэкенда вернул HTTP {error.status}") from None
    except BackendUnavailableError, JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise RegistrationError("не удалось получить ответ API бэкенда") from None
    except SQLAlchemyError:
        raise RegistrationError("ошибка PostgreSQL") from None
    except TelegramUserLinkConflictError:
        raise RegistrationError("конфликт сохранённой связи") from None
