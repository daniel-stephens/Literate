@AGENTS.md

Claude Code notes:
- The Reviewer must run as a separate process via `scripts/review.sh`, not as part of this conversation.
  If the script cannot run, use a subagent with only the issue, `docs/SPEC.md`, `AGENTS.md`,
  `prompts/review.md` and the diff as its context, and say in the PR that the fallback was used.
- Keep the task list current: one task per backlog item in progress, ticked when its PR merges.
