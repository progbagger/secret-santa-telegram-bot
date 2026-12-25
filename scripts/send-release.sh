#!/usr/bin/env bash
set -euo pipefail
umask 077

fail() {
    printf 'Ошибка: %s\n' "$1" >&2
    exit 1
}

port=${SSH_PORT:-22}
[[ "$SSH_HOST" =~ ^[A-Za-z0-9][A-Za-z0-9.:-]*$ && "$SSH_USER" =~ ^[A-Za-z0-9_][A-Za-z0-9_-]*$ ]] \
    || fail 'Задай адрес и пользователя SSH в Environment production'
[[ "$port" =~ ^[1-9][0-9]{0,4}$ && "$port" -le 65535 && "$DEPLOY_DIRECTORY" =~ ^/[A-Za-z0-9_./-]+$ && \
   "$COMPOSE_PROJECT" =~ ^[a-z0-9][a-z0-9_-]{0,60}$ ]] \
    || fail 'Проверь порт SSH, каталог и имя проекта Compose в Environment production'
[[ -n "$SSH_KEY" && -n "$SSH_KNOWN_HOSTS" ]] || fail 'Задай ключ SSH и проверенный known_hosts'

directory=$(mktemp -d)
trap 'rm -f -- "$directory/key" "$directory/known_hosts"; rmdir -- "$directory"' EXIT
printf '%s\n' "$SSH_KEY" > "$directory/key"
printf '%s\n' "$SSH_KNOWN_HOSTS" > "$directory/known_hosts"
unset SSH_KEY SSH_KNOWN_HOSTS

remote() {
    ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes \
        -o "UserKnownHostsFile=$directory/known_hosts" -o GlobalKnownHostsFile=/dev/null \
        -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        -i "$directory/key" -p "$port" "$SSH_USER@$SSH_HOST" \
        "cd $DEPLOY_DIRECTORY && python3.14 scripts/deploy.py --project $COMPOSE_PROJECT" "$@"
}

log="$RUNNER_TEMP/production.log"
status=0
case "$OPERATION" in
    trial)
        case "$PRODUCTION_ARCH" in
            amd64|arm64) expected_platform="linux/$PRODUCTION_ARCH" ;;
            *) fail 'Ожидалась архитектура amd64 или arm64' ;;
        esac
        release="$RUNNER_TEMP/release"
        jq -e --arg sha "$SOURCE_SHA" '.sha == $sha' "$release/release.json" > /dev/null \
            || fail 'Артефакт относится к другому SHA'
        jq -e --arg platform "$expected_platform" '.platform == $platform' "$release/release.json" > /dev/null \
            || fail "Для production нужен артефакт $expected_platform"
        image=$(jq -er '.image' "$release/release.json")
        checksum=$(jq -er '.archive_sha256' "$release/release.json")
        [[ "$image" =~ ^sha256:[0-9a-f]{64}$ && "$checksum" =~ ^[0-9a-f]{64}$ && \
           "$GITHUB_RUN_ID" =~ ^[1-9][0-9]{0,19}$ ]] || fail 'Неверные данные релиза'
        printf '%s  %s\n' "$checksum" "$release/image.tar.gz" | sha256sum -c - > /dev/null 2>&1 \
            || fail 'Контрольная сумма скачанного архива не совпала'
        docker image load --quiet --input "$release/image.tar.gz" > /dev/null \
            || fail 'Не удалось загрузить проверяемый архив'
        platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image") \
            || fail 'Архив не содержит образ с ожидаемым Docker ID'
        [[ "$platform" == "$expected_platform" ]] || fail "Платформа образа $platform: ожидалась $expected_platform"

        present=$(remote has-image "$image" < /dev/null)
        case "$present" in
            present) archive=/dev/null ;;
            missing) archive="$release/image.tar.gz" ;;
            *) fail 'Не удалось определить наличие образа на сервере' ;;
        esac
        printf 'Пробный запуск `%s` для `%s`, образ `%s`\n\n' \
            "$GITHUB_RUN_ID" "$SOURCE_SHA" "$image" >> "$GITHUB_STEP_SUMMARY"
        remote trial "$GITHUB_RUN_ID" "$image" "$checksum" < "$archive" | tee "$log" || status=$?
        ;;
    confirm|rollback)
        [[ "$TRIAL_ID" =~ ^[1-9][0-9]{0,19}$ ]] || fail 'Неверный ID пробного запуска'
        printf 'Операция `%s` для пробного запуска `%s`\n\n' "$OPERATION" "$TRIAL_ID" >> "$GITHUB_STEP_SUMMARY"
        remote "$OPERATION" "$TRIAL_ID" < /dev/null | tee "$log" || status=$?
        ;;
    *) fail 'Неизвестная операция' ;;
esac
sed 's/^/    /' "$log" >> "$GITHUB_STEP_SUMMARY"
exit "$status"
