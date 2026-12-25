#!/usr/bin/env bash
# Independent review of a pull request by a fresh agent process.
#
# Usage: scripts/review.sh <pr-number>
# Env:   REVIEWER=claude|codex   force a reviewer (default: the tool that is NOT the builder, if installed)
#        BUILDER=claude|codex    which tool is building (set by the kickoff prompt)
#        REVIEW_MODEL            model for a claude reviewer (default: opus)
#        REVIEW_EFFORT           effort for a claude reviewer (default: medium)
#
# Exit codes: 0 = APPROVE, 1 = CHANGES_REQUESTED, 2 = the review could not run.
# The review is posted on the PR as a comment whose first line is the verdict.

set -euo pipefail

PR="${1:?usage: scripts/review.sh <pr-number>}"
ROOT="$(git rev-parse --show-toplevel)"
WORK="$ROOT/.review/pr-$PR"
WT="$WORK/checkout-pr$PR" # its own compose project and test database: make check names them after the folder
# (unique per PR, not per round: two rounds of one PR at once would still share them, and $WORK)
mkdir -p "$WORK"

# ---- choose the reviewer -------------------------------------------------------------------------
have() { command -v "$1" >/dev/null 2>&1; }
pick_reviewer() {
  if [[ -n "${REVIEWER:-}" ]]; then echo "$REVIEWER"; return; fi
  case "${BUILDER:-}" in
    claude) have codex && { echo codex; return; } ;;
    codex)  have claude && { echo claude; return; } ;;
  esac
  have claude && { echo claude; return; }
  have codex && { echo codex; return; }
  echo none
}
REV="$(pick_reviewer)"
if [[ "$REV" == none ]]; then
  echo "review.sh: neither claude nor codex is installed" >&2
  exit 2
fi

# ---- gather the inputs ---------------------------------------------------------------------------
gh pr view "$PR" --json number,title,body,headRefName,baseRefName > "$WORK/pr.json"
HEAD_REF="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["headRefName"])' "$WORK/pr.json")"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print("# "+d["title"]+"\n\n"+(d["body"] or ""))' \
  "$WORK/pr.json" > "$WORK/pr.md"

# A stacked PR names its issue as "Part of #N" (#558); "Closes #N" wins when both are there.
ISSUE="$(grep -oiE '(closes|fixes|resolves) #[0-9]+' "$WORK/pr.md" | head -n1 | grep -oE '[0-9]+' || true)"
if [[ -z "$ISSUE" ]]; then
  ISSUE="$(grep -oiE 'part of #[0-9]+' "$WORK/pr.md" | head -n1 | grep -oE '[0-9]+' || true)"
fi
if [[ -n "$ISSUE" ]]; then
  gh issue view "$ISSUE" --json title,body \
    --jq '"# " + .title + "\n\n" + .body' > "$WORK/issue.md"
else
  echo "No linked issue found in the PR body. That is itself a blocker." > "$WORK/issue.md"
fi

gh pr diff "$PR" > "$WORK/diff.patch"
gh pr view "$PR" --comments > "$WORK/history.md" || true
ROUND=$(( $(grep -c '^REVIEW VERDICT:' "$WORK/history.md" || true) + 1 ))

# Read-only checkout of the PR branch in its own worktree, so the Builder's tree is untouched.
git fetch --quiet origin "$HEAD_REF"
git worktree remove --force "$WT" >/dev/null 2>&1 || true
git worktree add --quiet --detach "$WT" "origin/$HEAD_REF"
# On exit: remove the checkout, and the containers and volumes a local `make check` started in it
# (compose.dev.yaml's project is named after the folder, so only this review's).
cleanup() {
  if [[ -f "$WT/compose.dev.yaml" ]] && command -v docker >/dev/null 2>&1; then
    (cd "$WT" && docker compose -f compose.dev.yaml down -v --remove-orphans >/dev/null 2>&1) || true
  fi
  git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# The check result the reviewer reports. By default it is CI's result for the PR's head commit
# (AGENTS.md §2 step 4): CI already runs `make check`, so running it again here only costs time.
# REVIEW_CHECK=local builds a .venv in the worktree and runs `make check` here instead; it is also
# the fallback when CI reports nothing for the PR.
CHECK_LOG="$WORK/check-round-$ROUND.log"
CHECK_MODE="${REVIEW_CHECK:-ci}"
if [[ "$CHECK_MODE" == ci ]]; then
  # Wait for a finished result. Just after a push CI has often not registered its checks yet ("no
  # checks reported"), and `gh pr checks` exits 8 while any check is pending: neither is a result.
  # No checks after REVIEW_CI_APPEAR seconds: this PR has no CI, run the check here. Still pending
  # after REVIEW_CI_TIMEOUT seconds: the result is "n/a" (not run), never a pending one.
  APPEAR_BY=$(( SECONDS + ${REVIEW_CI_APPEAR:-180} ))
  FINISH_BY=$(( SECONDS + ${REVIEW_CI_TIMEOUT:-2400} ))
  while :; do
    set +e
    gh pr checks "$PR" > "$CHECK_LOG" 2>&1
    CHECK_STATUS=$?
    set -e
    if [[ ! -s "$CHECK_LOG" ]] || grep -qi 'no checks reported' "$CHECK_LOG"; then
      if (( SECONDS >= APPEAR_BY )); then CHECK_MODE=local; break; fi
    elif [[ $CHECK_STATUS -ne 8 ]] && grep -qE $'\t(pass|fail|skipping|cancel)' "$CHECK_LOG"; then
      { echo "source: CI (gh pr checks $PR); make check was not run in this checkout"
        REVIEWED_SHA="$(git -C "$WT" rev-parse HEAD)"
        NOW_SHA="$(gh pr view "$PR" --json headRefOid --jq .headRefOid 2>/dev/null || true)"
        if [[ -n "$NOW_SHA" && "$NOW_SHA" != "$REVIEWED_SHA" ]]; then
          echo "warning: CI's result is for $NOW_SHA, but this checkout is $REVIEWED_SHA (pushed during the wait)"
        fi
        echo "exit status: $CHECK_STATUS"; } >> "$CHECK_LOG"
      break
    elif [[ $CHECK_STATUS -ne 8 && $CHECK_STATUS -ne 0 ]] && (( SECONDS >= FINISH_BY )); then
      { echo "source: gh pr checks failed without check rows (a GitHub error, not a CI result)"
        echo "exit status: n/a"; } >> "$CHECK_LOG"
      break
    elif (( SECONDS >= FINISH_BY )); then
      { echo "source: CI (gh pr checks $PR); still pending when review.sh stopped waiting"
        echo "exit status: n/a"; } >> "$CHECK_LOG"
      break
    fi
    sleep 20
  done
fi
if [[ "$CHECK_MODE" == local && -f "$WT/Makefile" ]]; then
  # The worktree has no .venv (git-ignored), so build one before `make check`. Runs with full
  # permissions here, not inside the read-only reviewer.
  ( cd "$WT" && make setup ) > "$WORK/setup-round-$ROUND.log" 2>&1 \
    || { echo "review.sh: make setup failed in the worktree; see $WORK/setup-round-$ROUND.log" >&2; exit 2; }
fi
if [[ "$CHECK_MODE" == ci ]]; then
  :
elif [[ -f "$WT/Makefile" ]]; then
  set +e
  ( cd "$WT" && make check ) > "$CHECK_LOG" 2>&1
  CHECK_STATUS=$?
  set -e
  echo "exit status: $CHECK_STATUS" >> "$CHECK_LOG"
else
  printf 'no Makefile in the checkout; make check not run\nexit status: n/a\n' > "$CHECK_LOG"
fi

# ---- build the prompt ----------------------------------------------------------------------------
PROMPT_FILE="$WORK/prompt.md"
{
  cat "$ROOT/prompts/review.md"
  echo
  echo "## Paths for this review (round $ROUND)"
  echo "- Issue: $WORK/issue.md"
  echo "- PR description: $WORK/pr.md"
  echo "- Diff: $WORK/diff.patch"
  echo "- Earlier rounds and replies: $WORK/history.md"
  echo "- Checkout of the PR branch (your working directory): $WT"
  echo "- The check result ($CHECK_MODE: CI's checks for the head commit, or \`make check\` run here by review.sh; the last line is the exit status): $CHECK_LOG"
  echo "- AGENTS.md and docs/SPEC.md are in that checkout."
} > "$PROMPT_FILE"

OUT="$WORK/review-round-$ROUND.md"

# ---- run it --------------------------------------------------------------------------------------
# CLI flags change between versions: the Lead checks them against `--help` during preflight and fixes
# this block if needed.
set +e
case "$REV" in
  claude)
    ( cd "$WT" && claude -p "$(cat "$PROMPT_FILE")" \
        --model "${REVIEW_MODEL:-opus}" --effort "${REVIEW_EFFORT:-medium}" \
        --allowedTools "Read,Grep,Glob,Bash(make setup),Bash(make check),Bash(make check:*),Bash(make test),Bash(pytest:*),Bash(ruff:*),Bash(mypy:*),Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(npm run lint),Bash(npm test)" \
        --add-dir "$WORK" ) > "$OUT"
    ;;
  codex)
    ( cd "$WT" && codex exec --sandbox read-only "$(cat "$PROMPT_FILE")" ) > "$OUT"
    ;;
esac
STATUS=$?
set -e

if [[ $STATUS -ne 0 || ! -s "$OUT" ]]; then
  echo "review.sh: reviewer ($REV) failed with status $STATUS" >&2
  exit 2
fi

# ---- post it -------------------------------------------------------------------------------------
# Keep everything from the verdict line on (drops any preamble the CLI printed).
BODY="$WORK/post-round-$ROUND.md"
if grep -q '^REVIEW VERDICT:' "$OUT"; then
  sed -n '/^REVIEW VERDICT:/,$p' "$OUT" > "$BODY"
else
  { echo "REVIEW VERDICT: CHANGES_REQUESTED"
    echo "Round: $ROUND"
    echo
    echo "The reviewer's output had no verdict line; treating as changes requested. Raw output:"
    echo; cat "$OUT"; } > "$BODY"
fi
# The commit the reviewer saw: scripts/land.sh measures what changed after an approval from it.
printf '\n\n_Reviewed by %s (independent process), round %s._\nReviewed commit: %s\n' \
  "$REV" "$ROUND" "$(git -C "$WT" rev-parse HEAD)" >> "$BODY"

gh pr comment "$PR" --body-file "$BODY"

if head -n1 "$BODY" | grep -qx 'REVIEW VERDICT: APPROVE[[:space:]]*'; then
  echo "APPROVE"; exit 0
else
  echo "CHANGES_REQUESTED"; exit 1
fi
