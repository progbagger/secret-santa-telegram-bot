from dataclasses import dataclass

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from secret_santa_telegram_bot.repositories.postgres.connection import get_connection
from secret_santa_telegram_bot.repositories.postgres.tables import telegram_users


class TelegramUserLinkConflictError(RuntimeError):
    """A user ID or confirmed private chat is already linked differently."""

    def __init__(self) -> None:
        super().__init__("Связь пользователя Telegram уже сохранена с другими данными")


@dataclass(frozen=True, slots=True)
class TelegramUserLink:
    telegram_user_id: int
    backend_user_id: int
    private_chat_id: int | None = None
    telegram_username: str | None = None


async def get_by_telegram_user_id(telegram_user_id: int) -> TelegramUserLink | None:
    query = select(telegram_users).where(telegram_users.c.telegram_user_id == telegram_user_id)
    async with get_connection() as connection:
        row = (await connection.execute(query)).one_or_none()

    if row is None:
        return None
    return TelegramUserLink(row.telegram_user_id, row.backend_user_id, row.private_chat_id, row.telegram_username)


async def find_by_username(username: str) -> list[TelegramUserLink]:
    columns = telegram_users.c
    query = select(telegram_users).where(columns.telegram_username == username, columns.private_chat_id.is_not(None))
    async with get_connection() as connection:
        rows = (await connection.execute(query)).all()
    return [
        TelegramUserLink(row.telegram_user_id, row.backend_user_id, row.private_chat_id, row.telegram_username)
        for row in rows
    ]


async def find_private_chat_id(backend_user_id: int) -> int | None:
    query = select(telegram_users.c.private_chat_id).where(telegram_users.c.backend_user_id == backend_user_id)
    async with get_connection() as connection:
        return (await connection.execute(query)).scalar_one_or_none()


async def save(link: TelegramUserLink) -> None:
    columns = telegram_users.c
    insert_link = (
        insert(telegram_users)
        .values(
            telegram_user_id=link.telegram_user_id,
            backend_user_id=link.backend_user_id,
            private_chat_id=link.private_chat_id,
            telegram_username=link.telegram_username,
        )
        .on_conflict_do_nothing()
        .returning(columns.telegram_user_id)
    )

    async with get_connection() as connection, connection.begin():
        if (await connection.execute(insert_link)).scalar_one_or_none() is not None:
            return

        # A separate statement sees the committed row after either unique index blocked the insert.
        confirm_chat = (
            update(telegram_users)
            .values(private_chat_id=func.coalesce(columns.private_chat_id, link.private_chat_id))
            .where(
                columns.telegram_user_id == link.telegram_user_id,
                columns.backend_user_id == link.backend_user_id,
            )
            .returning(columns.telegram_user_id)
        )
        if link.private_chat_id is not None:
            confirm_chat = confirm_chat.where(
                or_(columns.private_chat_id.is_(None), columns.private_chat_id == link.private_chat_id)
            ).values(telegram_username=link.telegram_username)
        if (await connection.execute(confirm_chat)).scalar_one_or_none() is None:
            raise TelegramUserLinkConflictError
