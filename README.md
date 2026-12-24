# secret-santa-telegram-bot

Telegram-клиент для проведения игр «Тайный Санта». Бот работает через long polling и обращается к [HTTP API бэкенда](https://github.com/progbagger/secret-santa-backend#http-api).

В личном чате `/start` регистрирует пользователя и открывает главное меню. Повторная команда открывает то же меню, даже если изменился username. В группе бот даёт ссылку на личный чат.

## Локальный запуск

Понадобятся Docker с Compose и токен бота из BotFather. Запусти [бэкенд и token-issuer](https://github.com/progbagger/secret-santa-backend#локальная-разработка) и задай одинаковый `TOKEN_BOT_CLIENT_SECRET` у token-issuer и бота.

В корне репозитория создай `.env` и подставь свои значения. В примере бэкенд и token-issuer доступны на хосте Docker Desktop по стандартным портам. Если используешь другой Docker Engine или удалённый бэкенд, укажи адреса, доступные из контейнера: `127.0.0.1` внутри контейнера указывает на сам контейнер.

```dotenv
TELEGRAM_BOT_TOKEN=123456:replace-with-botfather-token
BACKEND_API_BASE_URL=http://host.docker.internal:8000
TOKEN_ISSUER_URL=http://host.docker.internal:8001
TOKEN_BOT_CLIENT_SECRET=replace_with_token_issuer_bot_secret
POSTGRES_PASSWORD='replace_with_bot_db_password'
```

```bash
docker compose up --build --wait
docker compose logs -f bot
```

Compose ждёт готовности PostgreSQL и запускает polling после успешного применения миграций Alembic. `bot` и `migrate` используют один образ. Если бот не запустился из-за миграции, её результат можно посмотреть командой `docker compose logs migrate`.

`BACKEND_API_BASE_URL` и `TOKEN_ISSUER_URL` задаются без пути. При подключении по сети используй HTTPS. `TELEGRAM_API_BASE_URL` можно задать для локальной подмены Telegram Bot API. По умолчанию используется `https://api.telegram.org`.

Для polling используй токен без активного webhook и запускай один процесс на токен. Остановить контейнеры можно через `docker compose down`. Сервисный токен запрашивается при первом обращении к API и хранится в памяти процесса.

## PostgreSQL бота

База бота хранит связи между ID пользователей Telegram и бэкенда, а также ID подтверждённых личных чатов для доставки приглашений. В Compose бот и Alembic подключаются к `postgres:5432` внутри сети проекта. Порт БД на хосте не опубликован. Данные хранятся в томе `postgres-data` и сохраняются после `docker compose down`.

`POSTGRES_DB` и `POSTGRES_USER` можно задать при создании базы; по умолчанию используются `secret_santa_telegram_bot` и `secret_santa_bot` соответственно.

Чтобы отдельно запустить PostgreSQL и применить миграции до `head`:

```bash
docker compose up -d --wait postgres
docker compose run --build --rm migrate
```

### Запуск бота через `uv`

Для запуска вне контейнера установи Python 3.14 и `uv`, подготовь PostgreSQL, доступную с хоста, и добавь в `.env` её `POSTGRES_HOST`, пароль и при необходимости `POSTGRES_PORT` (по умолчанию `5432`), имя БД и пользователя. Замени адреса бэкенда и token-issuer на доступные с хоста, например `http://127.0.0.1:8000` и `http://127.0.0.1:8001`.

```bash
uv sync --locked
uv run --locked --env-file .env alembic upgrade head
uv run --locked --env-file .env secret-santa-telegram-bot
```

Функциональные тесты регистрации и хранилища поднимают собственную PostgreSQL в Docker и применяют миграции к пустой базе. При недоступном Docker сценарии, которым нужна база, пропускаются.

```bash
uv run --locked pytest tests/functional/test_start.py tests/functional/test_telegram_user_repository.py
```

## Обновление SDK бэкенда

Клиент в `src/secret_santa_telegram_bot/repositories/backend_sdk/` генерируется OpenAPI Generator с транспортом `aiohttp`. Версию исходного коммита бэкенда фиксирует `openapi/secret-santa-backend.revision`.

Запусти бэкенд из нужного коммита и скачай его `/openapi.json`. Сохрани нормализованный контракт в `openapi/secret-santa-backend.json` с сортировкой ключей и отступом в два пробела, затем обнови файл с SHA. Для генерации запусти скрипт из корня репозитория.

```bash
./scripts/generate-backend-sdk.sh
```

Скрипт использует `uvx` и `rsync`. Версия генератора закреплена в скрипте, параметры хранятся в `openapi/generator-config.json`. Коммить вместе снимок контракта, SHA и полученный SDK. Сервисная аутентификация реализована в `src/secret_santa_telegram_bot/repositories/backend.py` и обновляется отдельно.
