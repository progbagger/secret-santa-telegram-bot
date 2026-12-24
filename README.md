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

## PostgreSQL бота

База бота хранит связи между ID пользователей Telegram и бэкенда, а также ID подтверждённых личных чатов для доставки приглашений. Подключение хранилища к `/start` будет отдельной задачей; для текущего запуска polling база не требуется.

Для запуска базы установи Docker с Compose и добавь в `.env` в корне репозитория:

```dotenv
POSTGRES_PASSWORD='replace_with_bot_db_password'
```

`POSTGRES_DB` и `POSTGRES_USER` можно задать при создании базы; по умолчанию используются `secret_santa_telegram_bot` и `secret_santa_bot` соответственно.

```bash
docker compose up -d --wait postgres
docker compose run --rm migrate
```

Сервис `migrate` применяет все миграции Alembic до `head`. Он подключается к `postgres:5432` внутри сети Compose. Порт БД на хосте не опубликован. Данные хранятся в томе `postgres-data` и сохраняются при пересоздании контейнера и после `docker compose down`.

Для миграции отдельно запущенной БД задай `POSTGRES_HOST` и при необходимости `POSTGRES_PORT` (по умолчанию `5432`) вместе с учётными данными и выполни `uv run --locked --env-file .env alembic upgrade head`.

Функциональные тесты хранилища поднимают собственную PostgreSQL в Docker и применяют миграцию к пустой базе. При недоступном Docker эти тесты пропускаются.

```bash
uv run --locked pytest tests/functional/test_telegram_user_repository.py
```

## Обновление SDK бэкенда

Клиент в `src/secret_santa_telegram_bot/repositories/backend_sdk/` генерируется OpenAPI Generator с транспортом `aiohttp`. Версию исходного коммита бэкенда фиксирует `openapi/secret-santa-backend.revision`.

Запусти бэкенд из нужного коммита и скачай его `/openapi.json`. Сохрани нормализованный контракт в `openapi/secret-santa-backend.json` с сортировкой ключей и отступом в два пробела, затем обнови файл с SHA. Для генерации запусти скрипт из корня репозитория.

```bash
./scripts/generate-backend-sdk.sh
```

Скрипт использует `uvx` и `rsync`. Версия генератора закреплена в скрипте, параметры хранятся в `openapi/generator-config.json`. Коммить вместе снимок контракта, SHA и полученный SDK. Сервисная аутентификация реализована в `src/secret_santa_telegram_bot/repositories/backend.py` и обновляется отдельно.
