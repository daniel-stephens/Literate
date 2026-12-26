# AGENTS.md — How this repository is built

This repository is built by autonomous coding agents working the way a small engineering organization does:
every change starts as an issue, is built on a branch, goes up as a pull request, is reviewed by an
independent reviewer, is fixed until the review passes, and is merged. Then the next issue is opened.

This file is the operating manual. It applies to any coding agent (Claude Code, Codex, or another) and to
every role below. `CLAUDE.md` points here. Read this file in full at the start of every session.

What to build is in `docs/SPEC.md`. Decisions already made are in `docs/DECISIONS.md`. Progress so far is in
`docs/PROGRESS.md`. Read all three before doing anything else.

---

## 1. Roles

One agent session plays the **Lead** and the **Builder**. The **Reviewer** is always a separate process with
a fresh context, so the code is never graded by the session that wrote it.

| Role | Who runs it | Responsibilities | May not |
|---|---|---|---|
| **Lead** | The main session | Picks the next backlog item, writes the issue, sets acceptance criteria, decides merge or escalate, keeps `docs/PROGRESS.md` | Merge a PR with an unresolved blocker or major finding |
| **Builder** | The main session | Branches, writes code and tests, opens the PR, answers every review finding, pushes fixes | Edit the review, mark findings resolved without a change or a reasoned reply |
| **Reviewer** | `scripts/review.sh` (a new process, preferably a different tool or model) | Reads the issue, the spec and the diff; reports findings; gives a verdict | Edit code, push, merge, or see the Builder's conversation |

Reviewer selection, in `scripts/review.sh`: use the *other* tool when both are installed (Claude Code builds →
Codex reviews, and the reverse). If only one is installed, run it as a fresh non-interactive process. Set
`REVIEWER=claude|codex` to force one.

---

## 2. The loop

Repeat until the backlog in `docs/SPEC.md` is done or a stop condition (section 8) is hit.

### Step 1 — Open the issue (Lead)
1. Take the first backlog item in `docs/SPEC.md` whose dependencies are merged and which is not already
   open or done. Re-read the spec section it implements and the code it touches. From H9 on, the state
   is in `docs/backlog.yaml`: `scripts/backlog.py next` lists the items that can start, and the Lead
   records each change with `scripts/backlog.py set <id> <status> --issue N --pr N` in the progress PR
   (never in a feature PR, so parallel PRs do not edit the file).
   **Contract first:** when several items of a milestone will be built at once, the first PR of the
   milestone is its contract (interfaces, route table, data shapes, in code and in the SPEC), and the
   other items depend on it.
2. Refine it from what you have learned so far: split it if it would exceed ~600 changed lines (tests included; a branch that grows past that while
   being built is split before review), and note any
   assumption you have to make.
3. Create it: `gh issue create --title "<ID>: <title>" --body-file <tmp> --label <labels> --milestone "<M>"`.
   Body template:
   ```
   ## Goal
   One paragraph: what this delivers and why, linked to the SPEC section.
   ## Scope
   - in: …
   - out (explicitly not in this issue): …
   ## Acceptance criteria
   - [ ] Testable statement 1
   - [ ] Testable statement 2
   - [ ] `make check` passes
   ## Design notes
   Interfaces, files, data shapes. Assumptions made, and why.
   ## Depends on
   #<issue numbers>
   ```

### Step 2 — Build (Builder)
1. `git switch main && git pull && git switch -c <ID>-<short-slug>`.
2. Write the tests first for each acceptance criterion where practical, then the code.
3. Commit in small, meaningful commits. Messages use Conventional Commits and reference the issue:
   `feat(stage): add checkpoint transitions (#12)`.
4. Run `make check` (format, lint, type check, tests). Do not open a PR until it passes locally.
5. Update docs touched by the change (`README.md`, `docs/`). Write the changelog entry as a note file,
   `changes/<issue>.md` (one entry starting with `- `), and any decision as `decisions/<issue>.md` (rows
   of the `docs/DECISIONS.md` table). Do not edit `CHANGELOG.md` or `docs/DECISIONS.md` in a feature PR:
   every PR editing the same lines is what made parallel PRs conflict. `scripts/notes.py check`
   validates the files; the Lead runs `scripts/notes.py collect` in the progress PR. A decision is in
   force from the moment its note file is merged: read `decisions/` along with `docs/DECISIONS.md`.

### Step 3 — Open the PR (Builder)
`gh pr create --fill-first --body-file <tmp>` with this body:
```
Closes #<issue>

## What changed
## How it meets each acceptance criterion
- [x] criterion → where it is tested (file::test name)
## How to verify
Commands a reviewer can run.
## Risks and follow-ups
```

### Step 4 — Independent review (Reviewer)
Run `scripts/review.sh <PR number>`. It gives the Reviewer the issue, `docs/SPEC.md`, `AGENTS.md`, the
diff and the check result, runs it read-only, and posts the review on the PR as a comment. The check
result is CI's for the PR's head commit (the script waits for it); `REVIEW_CHECK=local` makes the script
run `make check` itself, which it also does when CI reports nothing. The Reviewer follows
`prompts/review.md`. Its findings are labelled:

- **blocker:** wrong behaviour, broken acceptance criterion, data loss, security problem, secret in the
  diff, tests that do not test what they claim, a design rule in SPEC §2 broken.
- **major:** missing tests for a branch that matters, an error not handled, an interface that will force a
  rewrite in a later backlog item, a missing doc for a public interface.
- **minor:** clarity, naming, small duplication, a weak test.
- **nit:** style taste. Never blocks.

Verdict: `APPROVE` (no blocker or major) or `CHANGES_REQUESTED`.

Note: GitHub does not let an account approve its own PR, so the verdict is posted as a PR comment that
starts with `REVIEW VERDICT: APPROVE` or `REVIEW VERDICT: CHANGES_REQUESTED`. That comment is the gate.

### Step 5 — Address the findings (Builder)
For **every** finding, either fix it or reply with a reason it should not change. Then post one PR comment
listing each finding as `fixed in <commit>` or `declined: <reason>`. Blockers and majors are always fixed
in the PR. A minor or nit is fixed in the PR only when the fix is a few lines; the rest go into **one**
follow-up issue per PR labelled `tech-debt`, and the reply lists them as `deferred: #<issue>`. A
re-review does not reopen a deferred minor.
After `CHANGES_REQUESTED`: run `make check`, push, and run `scripts/review.sh <PR>` again. The re-review
checks that every earlier finding was handled and looks for new problems introduced by the fixes.
After `APPROVE` with minors or nits: push the small fixes and post the reply; there is no further round.
The PR lands on green CI (step 6), provided the fixes pushed after the approval change no more than
80 lines; more than that is reviewed again. The count runs from the commit named in the verdict
(`Reviewed commit:`), so do not rebase or merge `main` into the branch after an approval unless you
must: that counts `main`'s lines too and the PR is reviewed again.

At most **3 review rounds** per PR. If a blocker or major is still open after round 3, the Lead labels the
PR `needs-human`, writes up the disagreement in a PR comment, leaves it open, and moves to the next issue
that does not depend on it.

### Step 6 — Merge (Lead)
Merge only when all of these are true:
- The latest review verdict is `APPROVE`.
- `make check` passes on the branch, and CI is green if CI is set up.
- Every acceptance criterion in the issue is ticked, with a test named for it in the PR body.
- No secrets, keys, `.env` files or large binaries are in the diff.

Then: `scripts/land.sh <PR>`, which waits for CI, checks the first two conditions and the 80-line limit
of step 5 itself, and merges with `--squash --delete-branch` or says which condition failed. The Lead
still checks the last two by reading the PR. Then `git switch main && git pull` (or `git fetch` in a
worktree).

### Step 7 — Record and continue (Lead)
1. Append to `docs/PROGRESS.md`: date-time, issue, PR, review rounds, what was learned, cost spent so far.
2. If a decision was made that a later issue depends on, add it to `docs/DECISIONS.md`.
3. If the work revealed new tasks, add them to the backlog in `docs/SPEC.md` (as part of the next PR or as
   a small `chore` PR of its own, which also goes through review).
4. Keep `docs/PROGRESS.md` short: when the Merged PRs table passes 15 rows, move the older rows to
   `docs/progress-archive.md`, which sessions do not need to read.
5. Go back to Step 1. Take an issue from open to merged within one session where possible: every new
   session pays to re-read this file, the spec, the decisions and the progress log.

---

## 3. Definition of done (every PR)

- Acceptance criteria met and each one tested.
- `make check` is clean: `ruff format --check`, `ruff check`, `mypy` on `src/`, `pytest`, and for the web
  UI `npm run lint && npm run build && npm test`. From H10-1 the server's tests are part of `pytest` and
  need Postgres: `make check` starts the `db` service of `compose.dev.yaml` (Docker must be running) and
  CI uses a Postgres service.
- `make e2e` (from H9-3) runs the browser tests on the fake runtime. It is not part of `make check`; it
  must pass, and the PR must say so, for every PR that changes an API route, the store or a page it walks.
- Unit tests never call a real LLM or a real network service: they use the fake runtime and recorded
  fixtures. Live calls only happen in `make eval`, which is never part of `make check`.
- Public functions and classes have type hints and a docstring.
- No `TODO` without an issue number.
- Docs updated, and a note file in `changes/` (§2 step 2).

---

## 4. Engineering standards

- **Python 3.11+**, package `literate` under `src/`, managed with `uv` (fall back to `pip` + `venv` if `uv`
  is unavailable). Dependencies pinned in `pyproject.toml`.
- **Frontend:** `web/`, React + TypeScript + Vite. Keep it small; no global state library until needed.
- **Layout:** `src/literate/{core,runtime,tools,stages,connectors,ingest,export,api}`, `tests/` mirrors it.
  The Django server is `src/literate_server/` with its tests in `tests/server/` (SPEC §3.10); `literate`
  never imports `literate_server` or Django; `src/literate/api` holds the routes' logic, which the
  Django server declares (FastAPI was removed in H10-6b).
  Docker and compose files live at the repository root; browser tests in `web/e2e/`.
- **Database:** every schema change is a Django migration in the same PR; a migration never edits or
  deletes rows of an append-only record.
- **Errors:** never swallow an exception silently. Agent and tool failures become recorded events with a
  reason, and the stage returns to `drafting` or `failed`, never to a fake success.
- **Logging:** structured (JSON lines) to the project's `audit.jsonl` for anything a reviewer of the
  literature review would need; normal logs to stderr.
- **Determinism:** anything that can be seeded is seeded. Every LLM call records model, prompt hash,
  tokens and cost.
- **Prototype code:** the old prototype lives next to this repo at `../LiteratureAgent/` (preflight records
  the actual path in `docs/PROGRESS.md`). It is read-only source
  material. Port code by copying it into this repo, adapting it, adding tests, and saying in the commit
  message which prototype file it came from. Never import from the prototype and never modify it.

---

## 5. Secrets and spending

- API keys come from environment variables: `OPENAI_API_KEY` (the only LLM key available now; the harness
  defaults to the OpenAI runtime), optionally `ANTHROPIC_API_KEY` later, and the database keys listed in
  `docs/SPEC.md`. Read them from the environment or a git-ignored `.env`. The prototype's
  `../LiteratureAgent/.env` may be copied to `./.env` on first run; never print its contents, never commit it.
- `.gitignore` must cover `.env`, `projects/*/` run output (except fixtures), `node_modules/`, caches.
- Spending cap for live LLM calls across the whole run: **$100** (raised from $25 to $50 by the owner
  on 2026-12-25, and to $100 on 2026-12-26). The harness's cost tracker enforces only each live run's own
  cap, `LITERATE_BUDGET_USD` (default $25). The $100 total is kept by hand: the Lead adds each run's cost
  to the running total in `docs/PROGRESS.md`, and skips a live eval that would cross $100, noting it there.

---

## 6. Git and GitHub rules

- Never commit to `main` directly after the initial scaffold; never force-push `main`; never rewrite merged
  history.
- One issue per PR, one PR per branch.
- Labels: `feature`, `bug`, `chore`, `docs`, `test`, `tech-debt`, `needs-human`, and one `stage:*` label for
  stage work. Milestones mirror the backlog's milestones (H0–H14).
- If `gh` is not authenticated or there is no remote, stop at preflight (section 7) and say what is needed.

---

## 7. Preflight (first session only, then whenever something is missing)

1. Confirm tools: `git`, `gh` (and `gh auth status`), `python3 --version` (3.11+), `uv` or `pip`, `node` (18+)
   and `npm`. Run `claude --help` and `codex --help` if present and note which reviewers are available.
   Check the CLI flags used in `scripts/review.sh` against `--help` output and fix the script if they
   differ.
2. If this folder is not a git repo: `git init -b main`, add the scaffold, first commit. If there is no
   remote: `gh repo create Literate --private --source . --push`. The repository is named **Literate**;
   if a repo with that name already exists on the account, use it as the remote instead of creating one.
3. Create the labels and milestones (section 6) if missing.
4. Find the prototype (`../LiteratureAgent/`, or `../` if this folder is still inside it) and record its
   path. Copy its `.env` to `./.env` if `./.env` is missing; confirm `OPENAI_API_KEY` is set (never print
   it). `ANTHROPIC_API_KEY` is not available: skip anything that needs it and say so in the PR.
5. Record the preflight result in `docs/PROGRESS.md`.

---

## 8. Stop conditions

Stop working (finish the current step cleanly, push, and write a summary in `docs/PROGRESS.md`) when any of
these happen:
- The backlog is done.
- The spending cap is reached.
- Three PRs in a row end as `needs-human`.
- A required tool or credential is missing and cannot be installed.
- An action would delete or overwrite anything outside this repository, or change the prototype.

When you stop for any of these reasons, also write the reason to `.run/STOP` (one line). The overnight
runner (`scripts/run-overnight.sh`) restarts the agent in a fresh session whenever a session ends without
that file, so a session that ends because its context filled up simply resumes from `docs/PROGRESS.md`
and the open issues and PRs on GitHub. On starting, always check GitHub for an open PR or issue in progress
and continue it before opening a new one.

Anything else is decided by the Lead: take the most reasonable reading of the spec, write the assumption in
the issue and in `docs/DECISIONS.md`, and keep going. Do not wait for a human.

---

## 9. End-of-run summary

Before stopping, write a dated section at the top of `docs/PROGRESS.md`:
- issues and PRs merged, with one line each
- PRs left `needs-human`, and what decision each needs
- eval results (see `docs/SPEC.md` §6) and cost spent
- the next three backlog items, and anything a human should look at first in the morning
