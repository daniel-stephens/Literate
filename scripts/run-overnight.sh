#!/usr/bin/env bash
# Runs the autonomous build until the Lead writes .run/STOP (backlog done or a stop condition hit),
# restarting the agent in a fresh session whenever one ends (for example because its context filled up).
# If a session ends within a few minutes (usually a usage limit or a rate limit), it waits and retries.
#
# Usage: scripts/run-overnight.sh claude|codex [max-sessions]
# On macOS, keep the machine awake with:  caffeinate -dimsu scripts/run-overnight.sh claude

set -uo pipefail

TOOL="${1:?usage: scripts/run-overnight.sh claude|codex [max-sessions]}"
MAX="${2:-200}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p .run
KICKOFF="$(sed -n '/^<!-- PROMPT START -->$/,/^<!-- PROMPT END -->$/p' KICKOFF.md | sed '1d;$d')"
export BUILDER="$TOOL"
SHORT=0

for ((i = 1; i <= MAX; i++)); do
  if [[ -f .run/STOP ]]; then
    echo "Stopped: $(cat .run/STOP)"
    exit 0
  fi
  LOG=".run/session-$(date +%Y%m%d-%H%M%S).log"
  echo "== $(date '+%H:%M') session $i ($TOOL) → $LOG"
  PROMPT="$KICKOFF

This is session $i of the run. If an earlier session was interrupted, resume from docs/PROGRESS.md and
the open issues and pull requests on GitHub before starting anything new."
  START=$(date +%s)
  case "$TOOL" in
    claude) claude -p "$PROMPT" --dangerously-skip-permissions > "$LOG" 2>&1 ;;
    codex)  codex exec --dangerously-bypass-approvals-and-sandbox "$PROMPT" > "$LOG" 2>&1 ;;
    *) echo "unknown tool: $TOOL"; exit 2 ;;
  esac
  RC=$?
  ELAPSED=$(( $(date +%s) - START ))
  echo "   exited with status $RC after $((ELAPSED / 60)) min"

  if (( ELAPSED < 180 )); then
    SHORT=$((SHORT + 1))
    # Back off: 10, 20, 30 … minutes, capped at 60. Usage limits usually reset within a few hours.
    WAIT=$(( SHORT * 10 )); (( WAIT > 60 )) && WAIT=60
    echo "   short session ($SHORT in a row); waiting $WAIT min before retrying. Last lines:"
    tail -n 5 "$LOG" | sed 's/^/     /'
    sleep $(( WAIT * 60 ))
  else
    SHORT=0
    sleep 5
  fi
done

echo "Reached $MAX sessions without a STOP file; see docs/PROGRESS.md."
