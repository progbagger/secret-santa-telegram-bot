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

## Деплой в production

Workflow **«Проверки»** проверяет код, запускает тесты с PostgreSQL и проверяет образ через Compose на нативных раннерах AMD64 и ARM64. **«Деплой в production»** автоматически разворачивает ровно тот SHA, который прошёл CI на `push` в `main`, если SHA получен при мерже PR с изменениями в `src/`, `migrations/`, `Dockerfile`, `.dockerignore`, `compose.yaml`, `alembic.ini`, `pyproject.toml` или `uv.lock`. Проверки открытого PR, прямой push без связанного смерженного PR и изменения только в документации или workflow не запускают выкладку.

Владелец репозитория может запустить тот же деплой вручную: **Actions → Деплой в production → Run workflow → main**. Будет использован SHA ветки `main` на момент запуска. Выкладки выполняются по одной; сервер пропускает SHA уже работающей здоровой версии и SHA, который старше версии установленного контейнера.

На Raspberry Pi Compose собирает образ `<проект>-bot:<SHA>` из выбранного коммита. После сборки сервер останавливает прежний poller, применяет миграции Alembic из нового образа и запускает `bot`, дожидаясь состояния `healthy`. Деплой использует существующие том PostgreSQL, прокси и внутреннюю сеть. Значение `BOT_IMAGE` для этой операции передаётся явно, поэтому закреплённый образ в `.env` не мешает обновлению.

### Настройка окружения

1. В настройках репозитория создай Environment `production` и в **Deployment branches and tags** разреши только ветку `main`. Для автоматической выкладки оставь **Required reviewers** пустым.
2. Задай переменные окружения GitHub:

   | Переменная | Значение |
   | --- | --- |
   | `PRODUCTION_HOST` | SSH-адрес сервера |
   | `PRODUCTION_SSH_PORT` | SSH-порт, по умолчанию `22` |
   | `PRODUCTION_SSH_USER` | `deploy` |

   В секретах **этого Environment** задай приватный ключ `PRODUCTION_SSH_KEY` и `PRODUCTION_SSH_KNOWN_HOSTS` со строкой `known_hosts`, сверенной с ключом сервера по доверенному каналу. Для нестандартного порта имя в строке имеет вид `[адрес]:порт`.
3. На Pi нужны Git, Docker с Compose и `/usr/bin/python3.14`. Пользователь `deploy` должен иметь доступ к Docker и чистому checkout в `/opt/apps/secret-santa-telegram-bot`, а `origin` — указывать на этот репозиторий. Настрой `.env` с адресами production-сервисов. Для прокси и внутренней сети используй локальный `compose.override.yaml`, исключённый из Git через `.git/info/exclude`. Ограничитель SSH использует постоянное имя Compose-проекта `secret-santa-telegram-bot`.
4. Установи `scripts/deploy-ssh.sh` как `/usr/local/libexec/secret-santa-telegram-bot-ssh` с владельцем `root` и правами `0755`. Для выделенного ключа Actions в `authorized_keys` пользователя `deploy` задай `restrict,command="/usr/local/libexec/secret-santa-telegram-bot-ssh"` перед публичной частью ключа. Ограничитель принимает только `deploy <полный SHA>`, сервер проверяет принадлежность SHA к `origin/main`.

### Переход работающей установки

1. До мержа заверши пробную выкладку старого workflow, если она есть. Перед обновлением сервера убедись, что в Actions нет незавершённых задач старого деплоя.
2. После мержа и успешного CI на `main` обнови чистый checkout и замени существующий ограничитель SSH для ключа бота. Сохрани `.env`, `compose.override.yaml`, том PostgreSQL и каталог `.production` вместе с конфигурацией прокси и прежними резервными копиями. На Pi выполни:

   ```bash
   (
     set -eu
     umask 022
     directory=/opt/apps/secret-santa-telegram-bot
     checkout_status=$(sudo -Hu deploy git -C "$directory" status --porcelain)
     test -z "$checkout_status"
     sudo -Hu deploy git -C "$directory" fetch --no-tags origin main
     sudo -Hu deploy git -C "$directory" switch --detach --no-overwrite-ignore FETCH_HEAD
     sudo install -o root -g root -m 0755 "$directory/scripts/deploy-ssh.sh" \
       /usr/local/libexec/secret-santa-telegram-bot-ssh
   )
   ```

3. Запусти **«Деплой в production»** вручную из `main`. В Actions проверь SHA и сообщение о готовности, а затем отправь боту `/start` в личном чате.

Если сборка не удалась, прежний бот продолжает работать. При ошибке миграции или запуска бот может остаться недоступным. В журнале Actions указан этап ошибки; после устранения причины запусти деплой из `main` снова. Автоматического отката нет. Для дальнейших выкладок используй workflow, чтобы запуск бота и миграций проходил под общей блокировкой.

## Обновление SDK бэкенда

Клиент в `src/secret_santa_telegram_bot/repositories/backend_sdk/` генерируется OpenAPI Generator с транспортом `aiohttp`. Версию исходного коммита бэкенда фиксирует `openapi/secret-santa-backend.revision`.

Запусти бэкенд из нужного коммита и скачай его `/openapi.json`. Сохрани нормализованный контракт в `openapi/secret-santa-backend.json` с сортировкой ключей и отступом в два пробела, затем обнови файл с SHA. Для генерации запусти скрипт из корня репозитория.

```bash
./scripts/generate-backend-sdk.sh
```

Скрипт использует `uvx` и `rsync`. Версия генератора закреплена в скрипте, параметры хранятся в `openapi/generator-config.json`. Коммить вместе снимок контракта, SHA и полученный SDK. Сервисная аутентификация реализована в `src/secret_santa_telegram_bot/repositories/backend.py` и обновляется отдельно.
