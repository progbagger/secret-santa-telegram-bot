#!/bin/sh
set -eu

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
output=$(mktemp -d)
trap 'rm -rf -- "$output"' EXIT

uvx --from 'openapi-generator-cli[jdk4py]==7.28.0' openapi-generator-cli generate \
    --config "$repo/openapi/generator-config.json" \
    --input-spec "$repo/openapi/secret-santa-backend.json" \
    --output "$output" \
    --global-property apiDocs=false,modelDocs=false,apiTests=false,modelTests=false

generated="$output/secret_santa_telegram_bot/repositories/backend_sdk"
target="$repo/src/secret_santa_telegram_bot/repositories/backend_sdk"
test -f "$generated/api_client.py"
mkdir -p "$target"
rsync -rc --delete --exclude '__pycache__/' "$generated/" "$target/"
