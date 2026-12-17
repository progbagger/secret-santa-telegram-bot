import asyncio
import logging
import os

from aiogram.exceptions import TelegramAPIError
from aiogram.utils.token import TokenValidationError

from secret_santa_telegram_bot.config import ConfigurationError, Settings
from secret_santa_telegram_bot.polling import run_polling

logger = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(run_polling(Settings.from_environment(os.environ)))
    except ConfigurationError as error:
        logger.error("%s", error)
        return 2
    except TokenValidationError:
        logger.error("Проверьте значение TELEGRAM_BOT_TOKEN")
        return 2
    except TelegramAPIError as error:
        logger.error("Не удалось запустить polling Telegram (%s)", type(error).__name__)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
