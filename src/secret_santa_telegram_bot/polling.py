from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import PRODUCTION, TelegramAPIServer
from aiogram.exceptions import ClientDecodeError, TelegramNetworkError
from aiogram.methods import TelegramMethod
from aiogram.methods.base import Response

from secret_santa_telegram_bot.config import Settings
from secret_santa_telegram_bot.repositories.backend import BackendClient


class _TelegramSession(AiohttpSession):
    def check_response[T](self, bot: Bot, method: TelegramMethod[T], status_code: int, content: str) -> Response[T]:
        try:
            return super().check_response(bot, method, status_code, content)
        except ClientDecodeError:
            # aiogram includes the entire unparseable Telegram update in this error.
            raise TelegramNetworkError(method=method, message="Некорректный ответ Telegram Bot API") from None


async def run_polling(settings: Settings) -> None:
    api = TelegramAPIServer.from_base(settings.telegram_api_base_url) if settings.telegram_api_base_url else PRODUCTION
    dispatcher = Dispatcher()

    async with (
        Bot(settings.telegram_bot_token, session=_TelegramSession(api=api, timeout=30)) as bot,
        BackendClient(
            api_base_url=settings.backend_api_base_url,
            token_issuer_url=settings.token_issuer_url,
            client_secret=settings.token_bot_client_secret,
        ) as backend_client,
    ):
        await dispatcher.start_polling(bot, backend_client=backend_client, close_bot_session=False)
