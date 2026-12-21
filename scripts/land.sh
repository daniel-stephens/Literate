#!/usr/bin/env bash
# Merge a pull request when, and only when, it may land (AGENTS.md §2, step 6):
# the latest review verdict is APPROVE, at most a small fix was pushed after it, and CI is green.
#
# Usage: scripts/land.sh <pr-number>          waits for CI to finish, then merges or says why not
# Env:   LAND_WAIT=0                          do not wait for CI; decide on its state now
set -euo pipefail

PR="${1:?usage: scripts/land.sh <pr-number>}"
HERE="$(cd "$(dirname "$0")" && pwd)"

# Wait until CI has registered its checks for the head commit and they have finished: just after a
# push `gh pr checks --watch` returns at once, because there is nothing to watch yet.
if [[ "${LAND_WAIT:-1}" != 0 ]]; then
  UNTIL=$(( SECONDS + ${LAND_TIMEOUT:-2400} ))
  while (( SECONDS < UNTIL )); do
    set +e
    OUT="$(gh pr checks "$PR" 2>&1)"
    STATUS=$?
    set -e
    if [[ $STATUS -ne 8 ]] && grep -qE $'\t(pass|fail|skipping|cancel)' <<< "$OUT"; then break; fi
    sleep 20
  done
fi

JSON="$(gh pr view "$PR" --json comments,statusCheckRollup,headRefOid)"
BASE="$(printf '%s' "$JSON" | python3 "$HERE/land.py" base)"
HEAD="$(printf '%s' "$JSON" | python3 -c 'import json,sys;print(json.load(sys.stdin)["headRefOid"])')"
# Lines changed since the commit the reviewer saw. Unknown (no reviewed commit in the verdict, or the
# comparison fails) means no merge. The comparison is from the two commits' common ancestor, so
# merging or rebasing onto a newer main after the approval counts main's lines too: review again then.
LINES=unknown
if [[ -n "$BASE" && "$HEAD" == "$BASE"* ]]; then
  LINES=0
elif [[ -n "$BASE" ]]; then
  LINES="$(gh api "repos/{owner}/{repo}/compare/$BASE...$HEAD" \
    --jq '[.files[] | .additions + .deletions] | add // 0' 2>/dev/null)" || LINES=unknown
  [[ "$LINES" =~ ^[0-9]+$ ]] || LINES=unknown
fi

if REASON="$(printf '%s' "$JSON" | python3 "$HERE/land.py" decide "$LINES")"; then
  echo "land.sh: PR #$PR: $REASON; merging"
  gh pr merge "$PR" --squash --delete-branch
else
  echo "land.sh: PR #$PR not merged: $REASON" >&2
  exit 1
fi
