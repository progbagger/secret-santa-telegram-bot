# secret-santa-telegram-bot

Telegram-клиент для проведения игр «Тайный Санта». Бот работает через long polling и обращается к [HTTP API бэкенда](https://github.com/progbagger/secret-santa-backend#http-api).

В личном чате `/start` открывает меню с кнопками «Создать игру», «Мои игры», «Приглашения» и «Моё участие». При первом запуске бот регистрирует пользователя. Повторная команда открывает то же меню, даже если изменился username. В группе бот даёт ссылку на личный чат.

После `/start` под полем ввода появляется постоянная кнопка «Главное меню». Она возвращает в меню из любого раздела, в том числе из выбора получателей.

Кнопки меню обновляют то же сообщение. В длинных списках `<` и `>` переключают страницы. «Назад» возвращает на предыдущий экран и, если ты открывал карточку из списка, на ту же страницу.

## Игры организатора

1. Нажми «Создать игру» и отправь название от 1 до 120 символов обычным сообщением или через «Ответить». Бот отправит новое сообщение с итогом и кнопками. Если название не подошло, введи его ещё раз после подсказки. Чтобы отменить ввод, нажми «Назад» или отправь `/cancel`. Если во время ввода нажать «Главное меню», бот попросит выбрать: создать игру с таким названием или вернуться в меню.
2. Открой «Мои игры» и выбери игру. В карточке видны название, состояние набора и число участников. При каждом открытии бот заново загружает данные.

Если не удалось подтвердить создание игры, проверь «Мои игры», прежде чем повторять попытку.

### Набор и жеребьёвка

1. Если хочешь участвовать в своей игре, нажми «Участвовать» в карточке, пока набор открыт. Карточка покажет число участников и отметит, что ты в составе.
2. Когда состав готов, нажми «Закрыть набор». Если до жеребьёвки понадобится изменить состав, нажми «Открыть набор снова».
3. При закрытом наборе и как минимум двух участниках нажми «Провести жеребьёвку». В карточке появится статус «Жеребьёвка проведена». Состав зафиксирован, назначения в карточке организатора не отображаются.

После действия бот показывает актуальную карточку. Если для жеребьёвки не хватает участников, бот показывает всплывающее предупреждение, а карточку оставляет без изменений. Если кнопка устарела, продолжай с новой карточки.

## Участие в игре

В «Моём участии» видны все игры, в которых ты сейчас состоишь, в том числе игры, созданные тобой. Открой карточку, чтобы проверить состояние игры или посмотреть личный результат жеребьёвки.

- Чтобы выйти, нажми «Покинуть игру» и подтверди выход. «Назад» отменяет подтверждение. Выход доступен и при закрытом наборе, пока не проведена жеребьёвка.
- Если ты организатор, можешь также нажать «Выйти из состава» в карточке из «Моих игр». Игра останется у тебя, и ты по-прежнему сможешь ей управлять.
- После выхода игра исчезнет из «Моего участия». Если набор открыт, для повторного вступления приглашённому понадобится новое приглашение. Организатор может снова нажать «Участвовать».

## Приглашения

1. Пока набор открыт, нажми «Пригласить» в карточке игры. Через системную кнопку Telegram «Выбрать получателя» можно выбрать до десяти человек за раз. Кнопка остаётся доступной между группами.
2. Можно отправить список текстом: `@username, @123456789`. Разделяй адресатов пробелами, переносами строк или запятыми. По нику можно пригласить пользователя, который отправил боту `/start` с этим ником и всё ещё использует его. Если ник неизвестен, используй системный выбор или числовой `@ID`. Чтобы закончить выбор, нажми «Назад» или «Главное меню» либо отправь команду бота.
3. Бот покажет, сколько приглашений доставлено, сохранено без доставки или не удалось создать либо подтвердить. Если бот может написать получателю в личку, он пришлёт приглашение с кнопками «Вступить» и «Отказаться». Если сохранённое приглашение не удалось доставить, организатор получит ссылку для адресата. После `/start` получатель найдёт приглашение в разделе «Приглашения».
4. После ответа бот обновляет карточку приглашения. «Назад» открывает актуальный список. Принятое приглашение добавляет получателя в состав игры. Пока набор закрыт, ожидающие приглашения скрыты в списке и вступить по старой кнопке нельзя. При повторном открытии набора ожидающие приглашения снова появятся.

## Личный результат жеребьёвки

После вступления нажми «Кому я дарю?» в карточке из «Моего участия» или в сообщении «Ты вступил в игру». Если ты организатор и входишь в состав, та же кнопка есть в карточке игры из «Моих игр».

До жеребьёвки бот сообщит, что результата ещё нет. После неё он покажет твоего получателя отдельным сообщением в личке с защитой от пересылки. По той же кнопке результат можно открыть повторно, в том числе после перезапуска бота.

## Описание в Telegram

После выкладки обнови тексты профиля через BotFather:

- Короткое описание (`/setabouttext`): «Создавай игры „Тайный Санта“, проводи жеребьёвку и узнавай в личке, кому даришь.»
- Блок «Что умеет бот» (`/setdescription`): «Создавай игры „Тайный Санта“ и отправляй личные приглашения. Управляй набором и запускай жеребьёвку. Приглашения можно принять или отклонить. После жеребьёвки каждый участник может узнать в личке, кому он дарит.»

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

База бота хранит связи между ID пользователей Telegram и бэкенда и ID подтверждённых личных чатов. Для поиска адресата по нику бот сохраняет последний username из личного `/start` и проверяет его в Telegram перед созданием приглашения. В Compose бот и Alembic подключаются к `postgres:5432` внутри сети проекта. Порт БД на хосте не опубликован. Данные хранятся в томе `postgres-data` и сохраняются после `docker compose down`.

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

Функциональные тесты регистрации, игр организатора, приглашений, участия, личных результатов и хранилища поднимают собственную PostgreSQL в Docker и применяют миграции к пустой базе. При недоступном Docker сценарии, которым нужна база, пропускаются.

```bash
uv run --locked pytest tests/functional/test_start.py tests/functional/test_organizer_games.py \
  tests/functional/test_invitations.py tests/functional/test_draw_results.py \
  tests/functional/test_participations.py tests/functional/test_telegram_user_repository.py
```

## Деплой в production

Для выхода из игры боту нужен `leave_game_participation` из [бэкенда](https://github.com/progbagger/secret-santa-backend/pull/34). Сначала обнови бэкенд, затем бота.

Workflow **«Проверки»** проверяет код, запускает тесты с PostgreSQL и проверяет образ через Compose на нативных раннерах AMD64 и ARM64. **«Деплой в production»** автоматически разворачивает ровно тот SHA, который прошёл CI на `push` в `main`, если SHA получен при мерже PR с изменениями в `src/`, `migrations/`, `Dockerfile`, `.dockerignore`, `compose.yaml`, `alembic.ini`, `pyproject.toml` или `uv.lock`. Проверки открытого PR, прямой push без связанного смерженного PR и изменения только в документации или workflow не запускают выкладку.

Владелец репозитория может запустить тот же деплой вручную: **Actions → Деплой в production → Run workflow → main**. Будет использован SHA ветки `main` на момент запуска. Выкладки выполняются по одной; сервер пропускает SHA уже работающей здоровой версии и SHA старше начатой выкладки.

На Raspberry Pi Compose собирает образ `<проект>-bot:<SHA>` из выбранного коммита. После сборки сервер останавливает прежний poller, применяет миграции Alembic из нового образа и запускает `bot`, дожидаясь состояния `healthy`. Деплой использует существующие том PostgreSQL, прокси и внутреннюю сеть. Значение `BOT_IMAGE` для этой операции передаётся явно, поэтому закреплённый образ в `.env` не мешает обновлению.

Actions передаёт `deploy <полный SHA>` по SSH. Отдельная учётка `deploy-secret-santa-bot` передаёт запрос через Unix-сокет root-owned исполнителю systemd. Git checkout, Docker и production-конфигурация недоступны на запись SSH-учётке. Исполнитель проверяет, что SHA принадлежит доверенной `origin/main`.

### Настройка Raspberry Pi

1. После мержа и успешного CI на `main` убедись, что задачи старого деплоя завершились. На Pi нужны Git, Docker Compose, systemd и `/usr/bin/python3.14`. Создай свежий root-owned checkout вне `/opt/apps`, где общий пользователь `deploy` может менять каталоги.

   ```bash
   directory=/srv/secret-santa-telegram-bot
   sudo install -d -o root -g root -m 0750 "$directory"
   sudo -H git clone --single-branch --branch main \
     https://github.com/progbagger/secret-santa-telegram-bot.git "$directory"
   printf '%s\n' '/compose.override.yaml' | sudo tee -a "$directory/.git/info/exclude" >/dev/null
   sudo install -d -o root -g root -m 0700 "$directory/.production"
   ```

   Проверь и перенеси в новый каталог `.env`, `compose.override.yaml` и `.production/bot-proxy.json` как обычные файлы с владельцем `root` и правами `0600`. Сохрани имя Compose-проекта `secret-santa-telegram-bot`, том `secret-santa-telegram-bot_postgres-data` и сеть `secret-santa-services`. В override сохрани `network_mode: service:proxy` и настрой bind mount прокси на файл из нового checkout. При первой выкладке старый poller остановится до пересоздания прокси; при следующих выкладках неизменившийся прокси сохраняется. Прежние резервные копии остаются в старом каталоге.

2. Создай выделенную учётку с собственной группой. Не добавляй её в `docker` и не выдавай `sudo`. Публичный ключ Actions сохрани в `/etc/ssh/authorized_keys/deploy-secret-santa-bot` одной строкой `restrict <публичный ключ>` с владельцем `root` и правами `0644`.

   ```bash
   sudo groupadd --system deploy-secret-santa-bot
   sudo useradd --system --gid deploy-secret-santa-bot --home-dir /var/lib/deploy-secret-santa-bot \
     --no-create-home --shell /bin/sh --password '*' deploy-secret-santa-bot
   sudo install -d -o root -g root -m 0755 /var/lib/deploy-secret-santa-bot /etc/ssh/authorized_keys
   ```

   Добавь в `/etc/ssh/sshd_config.d/90-secret-santa-bot-deploy.conf`:

   ```sshconfig
   Match User deploy-secret-santa-bot
       AuthenticationMethods publickey
       AuthorizedKeysFile /etc/ssh/authorized_keys/%u
       ForceCommand /usr/bin/python3.14 -I /usr/local/libexec/secret-santa-bot-deploy-ssh.py request
       DisableForwarding yes
       PermitTTY no
       PermitUserRC no
   Match all
   ```

3. Из проверенного checkout установи исполнитель и юниты systemd. Эти файлы обновляет администратор отдельно от выкладки бота.

   ```bash
   directory=/srv/secret-santa-telegram-bot
   sudo install -o root -g root -m 0644 "$directory/scripts/deploy.py" \
     /usr/local/libexec/secret-santa-bot-deploy.py
   sudo install -o root -g root -m 0644 "$directory/scripts/deploy-ssh.py" \
     /usr/local/libexec/secret-santa-bot-deploy-ssh.py
   sudo install -o root -g root -m 0644 \
     "$directory/scripts/secret-santa-bot-deploy.socket" "$directory/scripts/secret-santa-bot-deploy@.service" \
     /etc/systemd/system/
   sudo systemd-analyze verify /etc/systemd/system/secret-santa-bot-deploy.socket \
     /etc/systemd/system/secret-santa-bot-deploy@.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now secret-santa-bot-deploy.socket
   sudo /usr/sbin/sshd -t && sudo systemctl reload ssh
   ```

### Настройка GitHub и первая выкладка

В Environment `production` разреши только ветку `main`. Для автоматической выкладки оставь **Required reviewers** пустым.

| Переменная | Значение |
| --- | --- |
| `PRODUCTION_HOST` | SSH-адрес сервера |
| `PRODUCTION_SSH_PORT` | SSH-порт, по умолчанию `22` |
| `PRODUCTION_SSH_USER` | `deploy-secret-santa-bot` |

В этом же Environment задай приватный ключ `PRODUCTION_SSH_KEY` и `PRODUCTION_SSH_KNOWN_HOSTS` со строкой `known_hosts`, сверенной с ключом сервера по доверенному каналу. Для нестандартного порта имя имеет вид `[адрес]:порт`.

Проверь, что у `deploy-secret-santa-bot` нет доступа к записи в Docker-сокет (`sudo -u deploy-secret-santa-bot test ! -w /var/run/docker.sock`), а SSH-вход новым ключом без команды отклоняется. Запусти **«Деплой в production»** вручную из `main`. Проверь SHA, состояние `healthy`, новый источник bind mount прокси, прежний том PostgreSQL и ответ на `/start` в личном чате. После успешной проверки отзови только прежний ключ этого workflow, сверив отпечаток и назначение; общая учётка `deploy` может обслуживать другие проекты.

Если сборка не удалась, прежний бот продолжает работать. При ошибке прокси, миграций или запуска бот может остаться недоступным. Этап ошибки виден в Actions, сообщения исполнителя — в `journalctl -u 'secret-santa-bot-deploy@*.service'`. После устранения причины повтори деплой из `main`. Автоматического отката нет.

## Обновление SDK бэкенда

Клиент в `src/secret_santa_telegram_bot/repositories/backend_sdk/` генерируется OpenAPI Generator с транспортом `aiohttp`. Версию исходного коммита бэкенда фиксирует `openapi/secret-santa-backend.revision`.

Запусти бэкенд из нужного коммита и скачай его `/openapi.json`. Сохрани нормализованный контракт в `openapi/secret-santa-backend.json` с сортировкой ключей и отступом в два пробела, затем обнови файл с SHA. Для генерации запусти скрипт из корня репозитория.

```bash
./scripts/generate-backend-sdk.sh
```

Скрипт использует `uvx` и `rsync`. Версия генератора закреплена в скрипте, параметры хранятся в `openapi/generator-config.json`. Коммить вместе снимок контракта, SHA и полученный SDK. Сервисная аутентификация реализована в `src/secret_santa_telegram_bot/repositories/backend.py` и обновляется отдельно.
