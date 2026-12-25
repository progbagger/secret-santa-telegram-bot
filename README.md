# secret-santa-telegram-bot

Telegram-клиент для проведения игр «Тайный Санта». Бот работает через long polling и обращается к [HTTP API бэкенда](https://github.com/progbagger/secret-santa-backend#http-api).

В личном чате `/start` открывает меню с кнопками «Создать игру» и «Мои игры». При первом запуске бот регистрирует пользователя. Повторная команда открывает то же меню, даже если изменился username. В группе бот даёт ссылку на личный чат.

## Игры организатора

1. Нажми «Создать игру» и ответь на сообщение бота названием от 1 до 120 символов. Чтобы отменить ввод, отправь `/cancel`.
2. Открой «Мои игры» и выбери игру. В карточке видны название, состояние набора и число участников. При каждом открытии бот заново загружает данные.

Если не удалось подтвердить создание игры, проверь «Мои игры», прежде чем повторять попытку.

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

Функциональные тесты регистрации, игр организатора и хранилища поднимают собственную PostgreSQL в Docker и применяют миграции к пустой базе. При недоступном Docker сценарии, которым нужна база, пропускаются.

```bash
uv run --locked pytest tests/functional/test_start.py tests/functional/test_organizer_games.py \
  tests/functional/test_telegram_user_repository.py
```

## Деплой в production

Workflow **«Проверки и релиз»** запускается на PR и при push в `main`: проверяет код, выполняет тесты с PostgreSQL и запускает собранный образ через Compose на нативных Linux-раннерах AMD64 и ARM64. После успешной проверки `main` в Actions остаются отдельные артефакты `release-amd64-<номер попытки>` и `release-arm64-<номер попытки>` с `image.tar.gz` и `release.json`. В метаданных указаны SHA коммита, платформа, SHA-256 архива и Docker ID образа (`sha256:…`). Артефакты хранятся до 90 дней; в публичном репозитории их могут скачать пользователи GitHub с доступом на чтение.

### Настройка окружения

1. В настройках репозитория создай Environment `production`. В **Deployment branches and tags** разреши только ветку `main`. Когда в `main` уже есть workflow с проверкой владельца, **Required reviewers** можно оставить пустым. Если доступен обход правил администраторами, отключи его.
2. Задай переменные окружения GitHub:

   | Переменная | Значение |
   | --- | --- |
   | `PRODUCTION_HOST` | SSH-адрес сервера |
   | `PRODUCTION_SSH_PORT` | SSH-порт, по умолчанию `22` |
   | `PRODUCTION_SSH_USER` | Пользователь с доступом к Docker и каталогу деплоя |
   | `PRODUCTION_DIRECTORY` | Абсолютный путь к рабочему каталогу бота |
   | `PRODUCTION_COMPOSE_PROJECT` | Постоянное имя Compose-проекта, которому принадлежит БД бота |
   | `PRODUCTION_ARCH` | `arm64` для Raspberry Pi (по умолчанию), `amd64` для Linux x86-64 |

   В секретах **этого Environment** задай приватный ключ `PRODUCTION_SSH_KEY` и `PRODUCTION_SSH_KNOWN_HOSTS` со строкой `known_hosts`, сверенной с ключом сервера по доверенному каналу. Для нестандартного порта имя в строке имеет вид `[адрес]:порт`.
3. На сервере установи Docker с Compose, `python3.14` и `jq`. Размести в рабочем каталоге доверенный checkout из `main` с `compose.yaml` и скриптами, заполни `.env` по примеру выше адресами production-сервисов. Когда меняется код деплоя или политика миграций, обновляй этот checkout из `main` между пробными запусками. Actions передаёт на сервер готовый образ и вызывает установленный скрипт.

Если `production` уже настроен с обязательными ревьюерами, сначала дождись мержа workflow с проверкой владельца и успешной сборки нужного релизного артефакта на `main`. Обнови доверенный checkout на сервере. Перед отключением **Required reviewers** убедись, что в Actions нет ожидающих запуска production-задач со старой версией workflow. Остальные настройки Environment и доступ через `deploy` сохрани.

### Первый управляемый релиз

Скачай артефакт успешного CI для `main`, соответствующий архитектуре Docker на сервере. Распакуй его и перенеси `release.json` и `image.tar.gz` на сервер. Из рабочего каталога укажи те же имя проекта и путь к артефакту:

```bash
project=secret-santa-bot
release=/path/to/release
export BOT_IMAGE="$(jq -er .image "$release/release.json")"
printf '%s  %s\n' "$(jq -er .archive_sha256 "$release/release.json")" "$release/image.tar.gz" \
  | sha256sum --check &&
  docker image load --input "$release/image.tar.gz" &&
  test "$(docker image inspect --format '{{.Id}}' "$BOT_IMAGE")" = "$BOT_IMAGE"
```

Продолжай после успешной проверки архива и совпадения ID с `release.json`. Для новой установки запусти Compose и передай работающий контейнер под управление:

```bash
docker compose --project-name "$project" up --no-build --wait
python3.14 scripts/deploy.py --project "$project" adopt "$BOT_IMAGE"
```

Для уже работающего Compose-проекта используй его существующее имя и том. Если работающий контейнер уже использует загруженный образ и имеет статус `healthy`, достаточно `adopt`. Иначе сначала сделай дамп базы бота и сверь головную ревизию образа с `alembic_version`:

```bash
(
  umask 077
  mkdir -p .production/backups &&
    docker compose --project-name "$project" exec -T postgres \
      sh -ec 'exec pg_dump --format=custom -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
      > ".production/backups/before-adopt-$(date -u +%Y%m%dT%H%M%SZ).dump"
)
docker compose --project-name "$project" exec -T postgres \
  sh -ec 'exec psql -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version_num FROM alembic_version"'
docker compose --project-name "$project" run --rm --no-deps --pull never migrate alembic heads
```

Для этого перехода ревизии должны совпадать. Сохрани имя старого контейнера и его политику перезапуска, отключи его автоматический перезапуск (`docker update --restart no`) и останови его. После остановки запусти новый:

```bash
docker compose --project-name "$project" run --detach --no-deps --pull never \
  --name "$project-bootstrap-bot" bot
docker inspect --format '{{.State.Health.Status}}' "$project-bootstrap-bot"
```

Если новый контейнер не стал `healthy`, останови и удали его, запусти прежний и верни его политику перезапуска. Если новый готов, удали остановленный старый контейнер и выполни `adopt`. После `adopt` управляй контейнерами бота через Actions: обычный `docker compose up` может запустить ещё один poller. `.production/state.json` и `.production/backups/` должны оставаться на сервере между запусками.

### Пробный запуск, подтверждение и откат

1. Как владелец репозитория открой **Actions → Деплой в production → Run workflow**, выбери ветку `main` и операцию `trial`, укажи полный `source_sha`. Для кандидата из PR укажи также `pull_request`: SHA должен быть текущим коммитом открытого PR в `main` и пройти CI. Одобрение PR для деплоя не требуется. Для релиза из `main` оставь `pull_request` пустым.
2. Workflow выберет образ для `PRODUCTION_ARCH` и проверит архив, Docker ID и платформу до подключения по SSH. Сервер загрузит образ, если его ещё нет, и сверит платформу со своим Docker. Затем он сохранит дамп и исходную ревизию, остановит старый контейнер, при необходимости применит миграции и дождётся успешного чтения обновлений Telegram и доступности таблицы в PostgreSQL. При ошибке будет предпринята попытка восстановления. В отчёте Actions видны ID пробного запуска, образы, ревизии и результат.
3. Проверь работу бота. Для завершения владелец запускает из `main` тот же workflow с `confirm` или `rollback` и указывает только `trial_id` из отчёта. `confirm` удаляет остановленный старый контейнер, а его образ оставляет на сервере. `rollback` возвращает работоспособную предыдущую версию и затем удаляет контейнер кандидата. Если текущий подтверждённый образ уже соответствует ID из артефакта `main`, повторный `trial` завершится без переключения.

### Политика миграций и восстановление

Переходы между разными ревизиями перечисляются в `scripts/migration-rollback.json` в доверенном checkout на сервере. Например, `{"0001:0002": "compatible"}` описывает переход `0001 → 0002`. При неизменившейся ревизии возвращается только код; переход к новой ревизии без записи в файле останавливается до миграции.

- `compatible` — старая версия работает с новой схемой; при откате сохраняется новая ревизия.
- `downgrade` — образ кандидата умеет вернуть прежнюю ревизию без потери записей, сделанных после обновления. Перед добавлением записи проверь это на PostgreSQL с данными, созданными после `upgrade`.
- `manual` — для перехода есть отдельный проверенный план восстановления. Если схему уже обновили, автоматический откат остановит кандидата и сообщит, что требуется вмешательство. Например, откат `0001 → base` удаляет таблицу пользователей и не подходит для автоматического `downgrade`.

После прерывания смотри ID и фазу в `.production/state.json`: для `starting` или `rolling_back` повтори `rollback`; для `confirming` повтори `confirm`. Если откат остановился на неизвестной или несовместимой ревизии, сначала выполни проверенный план восстановления с сохранением новых записей, затем повтори `rollback` с тем же ID. Дампы лежат в `.production/backups/` в формате `pg_dump --format=custom`; они не накатываются автоматически. Храни их с ограниченным доступом и следи за местом на диске. При очистке Docker сохраняй активный и предыдущий образы с локальными тегами `<проект>-release:<digest>`.

## Обновление SDK бэкенда

Клиент в `src/secret_santa_telegram_bot/repositories/backend_sdk/` генерируется OpenAPI Generator с транспортом `aiohttp`. Версию исходного коммита бэкенда фиксирует `openapi/secret-santa-backend.revision`.

Запусти бэкенд из нужного коммита и скачай его `/openapi.json`. Сохрани нормализованный контракт в `openapi/secret-santa-backend.json` с сортировкой ключей и отступом в два пробела, затем обнови файл с SHA. Для генерации запусти скрипт из корня репозитория.

```bash
./scripts/generate-backend-sdk.sh
```

Скрипт использует `uvx` и `rsync`. Версия генератора закреплена в скрипте, параметры хранятся в `openapi/generator-config.json`. Коммить вместе снимок контракта, SHA и полученный SDK. Сервисная аутентификация реализована в `src/secret_santa_telegram_bot/repositories/backend.py` и обновляется отдельно.
