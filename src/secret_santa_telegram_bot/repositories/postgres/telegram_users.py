from dataclasses import dataclass

from psycopg.errors import UniqueViolation
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from secret_santa_telegram_bot.repositories.postgres.connection import get_connection
from secret_santa_telegram_bot.repositories.postgres.tables import backend_user_id_constraint, telegram_users


class TelegramUserLinkConflictError(RuntimeError):
    """A user ID or confirmed private chat is already linked differently."""

    def __init__(self) -> None:
        super().__init__("Связь пользователя Telegram уже сохранена с другими данными")


@dataclass(frozen=True, slots=True)
class TelegramUserLink:
    telegram_user_id: int
    backend_user_id: int
    private_chat_id: int | None = None


async def get_by_telegram_user_id(telegram_user_id: int) -> TelegramUserLink | None:
    query = select(telegram_users).where(telegram_users.c.telegram_user_id == telegram_user_id)
    async with get_connection() as connection:
        row = (await connection.execute(query)).one_or_none()

    if row is None:
        return None
    return TelegramUserLink(row.telegram_user_id, row.backend_user_id, row.private_chat_id)


async def find_private_chat_id(backend_user_id: int) -> int | None:
    query = select(telegram_users.c.private_chat_id).where(telegram_users.c.backend_user_id == backend_user_id)
    async with get_connection() as connection:
        return (await connection.execute(query)).scalar_one_or_none()


async def save(link: TelegramUserLink) -> None:
    columns = telegram_users.c
    new_link = insert(telegram_users).values(
        telegram_user_id=link.telegram_user_id,
        backend_user_id=link.backend_user_id,
        private_chat_id=link.private_chat_id,
    )
    new_chat_id = new_link.excluded.private_chat_id
    query = new_link.on_conflict_do_update(
        index_elements=[columns.telegram_user_id],
        set_={"private_chat_id": func.coalesce(columns.private_chat_id, new_chat_id)},
        where=(columns.backend_user_id == new_link.excluded.backend_user_id)
        & or_(columns.private_chat_id.is_(None), new_chat_id.is_(None), columns.private_chat_id == new_chat_id),
    ).returning(columns.telegram_user_id)

    try:
        async with get_connection() as connection, connection.begin():
            saved_id = (await connection.execute(query)).scalar_one_or_none()
    except IntegrityError as error:
        if isinstance(error.orig, UniqueViolation) and error.orig.diag.constraint_name == backend_user_id_constraint:
            raise TelegramUserLinkConflictError from None
        raise

    if saved_id is None:
        raise TelegramUserLinkConflictError
