import asyncio
import logging
from pathlib import Path
from time import monotonic

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import PRODUCTION, TelegramAPIServer
from aiogram.exceptions import ClientDecodeError, TelegramNetworkError
from aiogram.methods import GetUpdates, TelegramMethod
from aiogram.methods.base import Response
from sqlalchemy import URL, select
from sqlalchemy.exc import SQLAlchemyError

from secret_santa_telegram_bot.config import Settings
from secret_santa_telegram_bot.handlers.draw_results import router as draw_results_router
from secret_santa_telegram_bot.handlers.games import router as games_router
from secret_santa_telegram_bot.handlers.invitations import PendingRecipients, close_picker_on_command
from secret_santa_telegram_bot.handlers.invitations import router as invitations_router
from secret_santa_telegram_bot.handlers.participations import router as participations_router
from secret_santa_telegram_bot.handlers.start import router as start_router
from secret_santa_telegram_bot.repositories.backend import BackendClient
from secret_santa_telegram_bot.repositories.postgres.connection import connect, get_connection
from secret_santa_telegram_bot.repositories.postgres.tables import telegram_users

logger = logging.getLogger(__name__)


class _TelegramSession(AiohttpSession):
    def __init__(self, *, api: TelegramAPIServer, health_file: Path | None) -> None:
        super().__init__(api=api, timeout=30)
        self._health_file = health_file
        self._next_health_check = 0.0

    def check_response[T](self, bot: Bot, method: TelegramMethod[T], status_code: int, content: str) -> Response[T]:
        try:
            return super().check_response(bot, method, status_code, content)
        except ClientDecodeError:
            # aiogram includes the entire unparseable Telegram update in this error.
            raise TelegramNetworkError(method=method, message="Некорректный ответ Telegram Bot API") from None

    async def make_request[T](self, bot: Bot, method: TelegramMethod[T], timeout: int | None = None) -> T:
        result = await super().make_request(bot, method, timeout)
        if self._health_file is not None and isinstance(method, GetUpdates) and monotonic() >= self._next_health_check:
            await self._refresh_health(self._health_file)
        return result

    async def _refresh_health(self, path: Path) -> None:
        self._next_health_check = monotonic() + 5
        ready = False
        try:
            async with asyncio.timeout(3), get_connection() as connection:
                await connection.execute(select(telegram_users.c.telegram_user_id).limit(0))
        except (SQLAlchemyError, TimeoutError) as error:
            logger.warning("PostgreSQL не готов (%s)", type(error).__name__)
        else:
            ready = True

        try:
            if ready:
                await asyncio.to_thread(path.touch)
            else:
                await asyncio.to_thread(path.unlink, missing_ok=True)
        except OSError as error:
            logger.warning("Не удалось обновить состояние polling (%s)", type(error).__name__)


async def run_polling(settings: Settings, database_url: URL, *, health_file: Path | None = None) -> None:
    api = TelegramAPIServer.from_base(settings.telegram_api_base_url) if settings.telegram_api_base_url else PRODUCTION
    dispatcher = Dispatcher()
    dispatcher.message.outer_middleware(close_picker_on_command)
    dispatcher.include_routers(start_router, invitations_router, games_router, draw_results_router)
    dispatcher.include_router(participations_router)

    if health_file is not None:
        await asyncio.to_thread(health_file.unlink, missing_ok=True)

    async with (
        connect(database_url),
        Bot(settings.telegram_bot_token, session=_TelegramSession(api=api, health_file=health_file)) as bot,
        BackendClient(
            api_base_url=settings.backend_api_base_url,
            token_issuer_url=settings.token_issuer_url,
            client_secret=settings.token_bot_client_secret,
        ) as backend_client,
    ):
        await dispatcher.start_polling(
            bot,
            backend_client=backend_client,
            pending_leaves={},
            pending_game_names={},
            pending_recipients=PendingRecipients(),
            close_bot_session=False,
            tasks_shutdown_timeout=5,
        )
