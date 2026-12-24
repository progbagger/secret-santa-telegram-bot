from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from secret_santa_telegram_bot.config import ConfigurationError

_engine: ContextVar[AsyncEngine | None] = ContextVar("postgres_engine", default=None)


def database_url_from_environment(environment: Mapping[str, str]) -> URL:
    host = environment.get("POSTGRES_HOST")
    if not host or not host.strip():
        raise ConfigurationError("Задайте переменную POSTGRES_HOST")
    password = environment.get("POSTGRES_PASSWORD")
    if not password or not password.strip():
        raise ConfigurationError("Задайте переменную POSTGRES_PASSWORD")

    port_error = ConfigurationError("В POSTGRES_PORT укажите порт от 1 до 65535")
    try:
        port = int(environment.get("POSTGRES_PORT", "5432"))
    except ValueError:
        raise port_error from None
    if not 1 <= port <= 65535:
        raise port_error

    return URL.create(
        "postgresql+psycopg",
        host=host,
        port=port,
        database=environment.get("POSTGRES_DB") or "secret_santa_telegram_bot",
        username=environment.get("POSTGRES_USER") or "secret_santa_bot",
        password=password,
    )


@asynccontextmanager
async def connect(database_url: URL) -> AsyncIterator[None]:
    """Provide a PostgreSQL connection pool for the current context."""
    engine = create_async_engine(database_url, pool_pre_ping=True, hide_parameters=True)
    with _engine.set(engine):
        try:
            yield
        finally:
            await engine.dispose()


@asynccontextmanager
async def get_connection() -> AsyncIterator[AsyncConnection]:
    """Acquire one connection from the current pool."""
    engine = _engine.get()
    if engine is None:
        raise RuntimeError("Вызовите connect() перед обращением к PostgreSQL")

    async with engine.connect() as connection:
        yield connection
