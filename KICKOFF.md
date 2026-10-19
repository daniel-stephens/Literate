# Kickoff

How to start the autonomous build, and the prompt each session receives.

## Before you go to bed (about 10 minutes)

1. Move this folder next to the prototype and name it Literate (it can't be called `Literate` inside
   LiteratureAgent, because the Mac treats it as the same name as the prototype's `literate/` folder):
   `mv ~/Desktop/LiteratureAgent/literate-harness ~/Desktop/Literate && cd ~/Desktop/Literate`
2. Make sure these work: `gh auth status` (log in with `gh auth login` if not), `python3 --version`
   (3.11+), `node --version` (18+), and `claude --version` and/or `codex --version`.
   Claude Code runs on your Claude login (`claude` then `/login`), not on an API key. Codex runs on your
   ChatGPT login or `OPENAI_API_KEY`. The harness itself uses `OPENAI_API_KEY` from the prototype's `.env`.
3. Make the scripts executable: `chmod +x scripts/*.sh`
4. Optional: install both Claude Code and Codex, so every PR is reviewed by the other tool.
5. Start the run, keeping the Mac awake:
   - Claude Code builds, Codex reviews: `caffeinate -dimsu scripts/run-overnight.sh claude`
   - Codex builds, Claude Code reviews: `caffeinate -dimsu scripts/run-overnight.sh codex`
6. In the morning, read the top of `docs/PROGRESS.md`, then look at the PRs labelled `needs-human` on GitHub.

The runner skips permission prompts (`--dangerously-skip-permissions` for Claude Code,
`--dangerously-bypass-approvals-and-sandbox` for Codex) because nobody will be there to approve them. That
means the agent can run any command as you. `AGENTS.md` limits it to this folder and forbids touching the
prototype, but if you want a hard boundary, run it in a separate user account or a container instead.

To stop early: `echo "stopped by owner" > .run/STOP` (the current session finishes its step, then exits),
or press Ctrl-C.

To run one session by hand instead, paste the prompt below into Claude Code or Codex in this folder.

## The prompt

<!-- PROMPT START -->
You are the engineering team building the LITERATE harness, working autonomously overnight with no human
available. Work exactly the way `AGENTS.md` describes: issue → branch → build with tests → pull request →
independent review by `scripts/review.sh` → address every finding → re-review → merge → record progress →
next issue.

Start by reading, in full: `AGENTS.md`, `docs/SPEC.md`, `docs/DECISIONS.md`, `docs/PROGRESS.md`. Then:
1. Run the preflight in `AGENTS.md` §7 if `docs/PROGRESS.md` does not record a successful preflight.
2. Check GitHub for an open PR or an issue already in progress, and finish it first.
3. Otherwise take the next item from the backlog in `docs/SPEC.md` §7 and run the loop.

Rules that matter most:
- Never merge without a `REVIEW VERDICT: APPROVE` comment from `scripts/review.sh` on the latest commit,
  a green `make check`, and every acceptance criterion tested.
- Never let the session that wrote the code be its own reviewer.
- Never call real LLMs or networks in unit tests; live calls only in `make eval`, within the budget.
- Never change anything outside this repository, and never modify the prototype in `../LiteratureAgent/`.
- Make reasonable assumptions instead of waiting; record each one in the issue and in
  `docs/DECISIONS.md` marked `assumed`.
- Keep going until a stop condition in `AGENTS.md` §8 is met. Do not stop after one PR. When you stop,
  write the end-of-run summary (§9) and the reason in `.run/STOP`.
<!-- PROMPT END -->
