#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf 'Ошибка: %s\n' "$1" >&2
    exit 1
}

case "$OPERATION" in
    confirm|rollback)
        [[ "$TRIAL_ID" =~ ^[1-9][0-9]{0,19}$ && -z "$SOURCE_SHA" && -z "$PR_NUMBER" ]] \
            || fail 'Для подтверждения и отката укажи только ID пробного запуска'
        exit 0
        ;;
    trial)
        [[ "$SOURCE_SHA" =~ ^[0-9a-f]{40}$ && -z "$TRIAL_ID" ]] \
            || fail 'Для пробного запуска укажи полный SHA; ID присвоит Actions'
        ;;
    *) fail 'Неизвестная операция' ;;
esac

workflow="repos/$GITHUB_REPOSITORY/actions/workflows/ci.yml"
if [[ -n "$PR_NUMBER" ]]; then
    [[ "$PR_NUMBER" =~ ^[1-9][0-9]{0,8}$ ]] || fail 'Неверный номер PR'
    reviews=$(gh api graphql -f owner="${GITHUB_REPOSITORY%%/*}" -f repo="${GITHUB_REPOSITORY#*/}" \
        -F number="$PR_NUMBER" -f query='
          query($owner: String!, $repo: String!, $number: Int!) {
            repository(owner: $owner, name: $repo) {
              pullRequest(number: $number) {
                state baseRefName headRefOid reviewDecision
                latestOpinionatedReviews(first: 100, writersOnly: true) {
                  pageInfo { hasNextPage }
                  nodes { state commit { oid } }
                }
              }
            }
          }')
    jq -e --arg sha "$SOURCE_SHA" '
      .data.repository.pullRequest |
      .state == "OPEN" and .baseRefName == "main" and .headRefOid == $sha and
      (.reviewDecision == null or .reviewDecision == "APPROVED") and
      .latestOpinionatedReviews.pageInfo.hasNextPage == false and
      (any(.latestOpinionatedReviews.nodes[]; .state == "APPROVED" and .commit.oid == $sha)) and
      (all(.latestOpinionatedReviews.nodes[]; .state != "CHANGES_REQUESTED"))
    ' <<< "$reviews" > /dev/null || fail 'Текущий SHA открытого PR в main должен иметь действующий аппрув'
    verified=$(gh api "$workflow/runs?event=pull_request&status=success&head_sha=$SOURCE_SHA&per_page=100" \
        --jq ".workflow_runs | any(.head_sha == \"$SOURCE_SHA\" and .conclusion == \"success\")")
    [[ "$verified" == true ]] || fail 'Для SHA не найден успешный CI pull request'
    printf 'Подтверждён SHA %s для PR #%s\n' "$SOURCE_SHA" "$PR_NUMBER"
    exit 0
fi

# Для main конкретный артефакт выбирает production-job, когда доступна переменная окружения.
if [[ $# == 0 ]]; then
    exit 0
fi
case "$1" in
    amd64|arm64) arch="$1" ;;
    *) fail 'Ожидалась архитектура amd64 или arm64' ;;
esac

runs=$(gh api "$workflow/runs?event=push&branch=main&status=success&head_sha=$SOURCE_SHA&per_page=100")
while read -r run attempt; do
    artifact="release-$arch-$attempt"
    available=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$run/artifacts?name=$artifact" \
        --jq '.artifacts | any(.expired == false)')
    if [[ "$available" == true ]]; then
        printf 'release_run=%s\nimage_artifact=%s\n' "$run" "$artifact" >> "$GITHUB_OUTPUT"
        printf 'Релиз SHA %s из CI run %s, артефакт %s\n' "$SOURCE_SHA" "$run" "$artifact"
        exit 0
    fi
done < <(jq -r --arg sha "$SOURCE_SHA" '
  .workflow_runs | sort_by(.id)[] |
  select(.head_sha == $sha and .head_branch == "main" and .event == "push" and .conclusion == "success") |
  [.id, .run_attempt] | @tsv
' <<< "$runs")
fail "Для SHA не найден доступный артефакт $arch успешного CI main"
