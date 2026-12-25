#!/bin/bash
set -euo pipefail

if ! [[ ${SSH_ORIGINAL_COMMAND:-} =~ ^deploy\ ([0-9a-f]{40})$ ]]; then
    echo 'SSH-ключ разрешает только deploy с полным SHA' >&2
    exit 1
fi

cd /opt/apps/secret-santa-telegram-bot
exec /usr/bin/python3.14 scripts/deploy.py --project secret-santa-telegram-bot "${BASH_REMATCH[1]}"
