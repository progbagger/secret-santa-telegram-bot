# secret-santa-telegram-bot

Telegram-клиент для проведения игр «Тайный Санта». Бот работает через long polling и обращается к [HTTP API бэкенда](https://github.com/progbagger/secret-santa-backend#http-api).

## Локальный запуск

Понадобятся Python 3.14, `uv` и токен бота из BotFather. Для запросов к API также запусти [бэкенд и token-issuer](https://github.com/progbagger/secret-santa-backend#локальная-разработка) и задай одинаковый `TOKEN_BOT_CLIENT_SECRET` у token-issuer и бота.

В корне репозитория создай `.env` и подставь свои значения. Адреса ниже соответствуют стандартным портам локального Compose бэкенда.

```dotenv
TELEGRAM_BOT_TOKEN=123456:replace-with-botfather-token
BACKEND_API_BASE_URL=http://127.0.0.1:8000
TOKEN_ISSUER_URL=http://127.0.0.1:8001
TOKEN_BOT_CLIENT_SECRET=replace_with_token_issuer_bot_secret
```

```bash
uv sync --locked
uv run --locked --env-file .env secret-santa-telegram-bot
```

`BACKEND_API_BASE_URL` и `TOKEN_ISSUER_URL` задаются без пути. При подключении по сети используй HTTPS. `TELEGRAM_API_BASE_URL` можно задать для локальной подмены Telegram Bot API. По умолчанию используется `https://api.telegram.org`.

Для polling используй токен без активного webhook и запускай один процесс на токен. Остановить процесс можно через `Ctrl+C` или `SIGTERM`. Сервисный токен запрашивается при первом обращении к API и хранится в памяти процесса.

## Обновление SDK бэкенда

Клиент в `src/secret_santa_telegram_bot/repositories/backend_sdk/` генерируется OpenAPI Generator с транспортом `aiohttp`. Версию исходного коммита бэкенда фиксирует `openapi/secret-santa-backend.revision`.

Запусти бэкенд из нужного коммита и скачай его `/openapi.json`. Сохрани нормализованный контракт в `openapi/secret-santa-backend.json` с сортировкой ключей и отступом в два пробела, затем обнови файл с SHA. Для генерации запусти скрипт из корня репозитория.

```bash
./scripts/generate-backend-sdk.sh
```

Скрипт использует `uvx` и `rsync`. Версия генератора закреплена в скрипте, параметры хранятся в `openapi/generator-config.json`. Коммить вместе снимок контракта, SHA и полученный SDK. Сервисная аутентификация реализована в `src/secret_santa_telegram_bot/repositories/backend.py` и обновляется отдельно.
