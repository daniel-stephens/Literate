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
WT="$WORK/checkout"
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

ISSUE="$(grep -oiE '(closes|fixes|resolves) #[0-9]+' "$WORK/pr.md" | head -n1 | grep -oE '[0-9]+' || true)"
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
trap 'git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || true' EXIT

# The worktree has no .venv (git-ignored), so build one there before `make check` below runs. Runs with
# full permissions here, not inside the read-only reviewer.
if [[ -f "$WT/Makefile" ]]; then
  ( cd "$WT" && make setup ) > "$WORK/setup-round-$ROUND.log" 2>&1 \
    || { echo "review.sh: make setup failed in the worktree; see $WORK/setup-round-$ROUND.log" >&2; exit 2; }
fi

# Run `make check` here too and hand the reviewer the log: the reviewer's tool sandbox does not always
# allow the exact command it tries (a pipe or a `cd` prefix is refused), and the Codex reviewer is
# read-only. The reviewer reports this result and may re-run the check if its sandbox allows.
CHECK_LOG="$WORK/check-round-$ROUND.log"
if [[ -f "$WT/Makefile" ]]; then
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
  echo "- \`make check\` output for this checkout, run by review.sh (last line is the exit status): $CHECK_LOG"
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
printf '\n\n_Reviewed by %s (independent process), round %s._\n' "$REV" "$ROUND" >> "$BODY"

gh pr comment "$PR" --body-file "$BODY"

if head -n1 "$BODY" | grep -qx 'REVIEW VERDICT: APPROVE[[:space:]]*'; then
  echo "APPROVE"; exit 0
else
  echo "CHANGES_REQUESTED"; exit 1
fi
