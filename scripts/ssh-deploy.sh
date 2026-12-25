#!/usr/bin/env bash
set -euo pipefail
umask 077

port=${SSH_PORT:-22}
if ! [[ "$DEPLOY_SHA" =~ ^[0-9a-f]{40}$ && "$SSH_HOST" =~ ^[A-Za-z0-9][A-Za-z0-9.:-]*$ &&
       "$SSH_USER" == deploy-secret-santa-bot && "$port" =~ ^[1-9][0-9]{0,4}$ && "$port" -le 65535 &&
       -n "$SSH_KEY" && -n "$SSH_KNOWN_HOSTS" ]]; then
    echo 'Проверь SHA, переменные и SSH-секреты Environment production' >&2
    exit 1
fi

directory=$(mktemp -d)
trap 'rm -f -- "$directory/key" "$directory/known_hosts"; rmdir -- "$directory"' EXIT
printf '%s\n' "$SSH_KEY" > "$directory/key"
printf '%s\n' "$SSH_KNOWN_HOSTS" > "$directory/known_hosts"
unset SSH_KEY SSH_KNOWN_HOSTS

ssh -F /dev/null -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes \
    -o "UserKnownHostsFile=$directory/known_hosts" -o GlobalKnownHostsFile=/dev/null \
    -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    -i "$directory/key" -p "$port" "$SSH_USER@$SSH_HOST" deploy "$DEPLOY_SHA" </dev/null
