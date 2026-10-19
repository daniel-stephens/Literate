# Progress

Newest run summary first. The Lead appends a line after every merged PR (AGENTS.md §2, step 7) and writes
an end-of-run summary before stopping (AGENTS.md §9).

## Merged PRs

| When | Issue | PR | Review rounds | Notes | Cost so far (USD) |
|---|---|---|---|---|---|
| 2026-10-18 21:45 | #1 H0-1 repo scaffold | #2 | 2 | Round 1 found the review gate itself could not run `make check` in a fresh worktree; `review.sh` now runs `make setup` there first. Session 1 ended mid round 2; session 2 resumed, re-ran the review (APPROVE) and merged. | 0.00 (no live LLM calls) |
| 2026-10-18 22:50 | #3 H0-2 ProjectStore | #4 | 3 | Round 1: re-validate records on append, add `protocol_version` to log models, hardening (temp-folder create, exclusive version files, Unicode upload names). Round 2: re-validate non-log writes, hard-link fallback, Windows fsync. Round 3 approved; its leftover minor and nits are tech-debt issue #5. Lesson: size issues to ~600 lines; the reviewer reads deeply and three rounds is the cap. | 0.00 (no live LLM calls) |
| 2026-10-18 23:20 | #6 H0-3 stage machine | #7 | 2 | Round 1: adopt in-memory state right after the event append, validate replayed state, human-only send-back, tripwire regex. Round 2 approved with two nits, folded into PR for H0-4. | 0.00 (no live LLM calls) |
| 2026-10-18 23:55 | #8 H0-4 runtime contract, fake runtime, cost tracker | #9 | 2 | Round 1: `price_source` on cost records, estimates that grow with tool results, per-task cap enforced, finite budgets only. Round 2 approved with one nit, folded into PR for H0-5. | 0.00 (no live LLM calls) |
| 2026-10-19 03:10 | #10 H0-5 openai runtime adapter | #11 | 3 | Round 1: price dated model names by their base entry so the pre-call estimate and the record agree, `content_filter`/empty answers are failures, module-wide no-network guard. Round 2: prefix matching under-priced `gpt-5-pro`/`o3-pro`; now only a trailing snapshot date is stripped, the expensive variants are listed, fallback raised to the table's ceiling. Round 3 approved (one nit, no action). Lesson: a pricing shortcut that can under-estimate is a major for the only spending guard. | 0.00 (no live LLM calls) |
| 2026-10-19 03:55 | #12 H0-6a tool registry and allowlists | #13 | 2 | Round 1 approved with two minors: validation messages quoted the offending value into the audit log (now cut at 300 chars); reserved names raised pydantic errors rather than `RegistryError` (now `ToolRegistry.add`/`tool` convert). Round 2 approved with two nits, folded into PR for H0-6b. | 0.00 (no live LLM calls) |
| 2026-10-19 04:40 | #14 H0-6b read tools | #15 | 3 | Round 1 approved with four minors: snippet centred on the earliest substring rather than the best term, unbounded `max_chars`, misleading note for an empty `paper_ids`, ASCII-only tokeniser. Round 2 approved with one minor (NFKC-normalise ligatures and decomposed accents). Round 3 approved. Lesson: the reviewer reads tool schemas as contracts; bound every numeric argument. | 0.00 (no live LLM calls) |
| 2026-10-19 05:40 | #16 H0-7 settings bundles | #17 | 2 | Round 1 (changes requested): a frozen pydantic model still let `required_fields` (a list) be changed in place through the shared bundle (now a tuple); `HumanChecks` lacked a mode/fraction rule; fractions were rounded by `:g`; `applies_to` accepted any string. Round 2 approved with one minor (lists must still validate into the tuple), fixed in the H0-8 PR. Lesson: `frozen=True` does not freeze collections; the reviewer checks. | 0.00 (no live LLM calls) |
| 2026-10-19 13:45 | #18 H0-8 CLI skeleton | #19 | 3 | Round 1 approved with four minors and four nits, all fixed (bundle nested under `settings` in `show`, stripped `--by`, blank `--name` refused, raw spend in JSON). Round 2 first failed on a reviewer usage limit and was re-run (APPROVE, one nit: strip approver ids in the machine, fixed in #22). Round 3 only re-approved a rebase over the #21 chore (CHANGELOG conflict). Lesson: a rebase changes the head commit, so the verdict has to be re-run; open stacked PRs only once their base has merged. | 0.00 (no live LLM calls) |
| 2026-10-19 14:40 | #25 chore: review.sh runs make check | #26 | 2 | The reviewer's tool sandbox refused `make check` in two rounds of PR #24 (it ran a piped or `cd`-prefixed variant the allowlist does not match), so the script now runs the check itself and hands over the log. Round 1 approved with one minor (log missing without a Makefile) and two nits, fixed; round 2 approved with one nit, folded into PR #24. | 0.00 (no live LLM calls) |
| 2026-10-19 15:00 | #22 H1-1 project brief, ProjectFlow, build_task | #24 | 3 | Rounds 1 and 2 could not run `make check` in the reviewer's sandbox (fixed by #26). Round 1: refuse `## ` heading lines in a section body, record a recreated brief, single trailing newline. Round 2: refuse non-printable approver ids. Round 3 approved with one minor (a project name could forge a brief heading), fixed in the H1-2a PR. Lesson: anything written into a Markdown document with fixed headings must be kept to one line. | 0.00 (no live LLM calls) |
| 2026-10-19 15:50 | #23 H1-2a protocol document | #28 | 2 | Round 1 major: the agent's output schema accepted questions the model refuses (one category, categories on a yes/no question, blank text), so a run would complete and only fail afterwards; questions are now `anyOf` two shapes, all text is non-blank in schema and model, categories bounded in both. Round 2 approved with one nit (comment linking the two rules), folded into H1-2b. Lesson: the runtime validates only the schema, so the schema must be at least as strict as the model. | 0.00 (no live LLM calls) |
| 2026-10-19 16:40 | #27 H1-2b scoping agent | #30 | 2 | Round 1 approved with four minors and two nits, all fixed: a tool-error test that did not check the error, no `agent.run` record or spend when the runtime raised, question lists shown twice, an unrecorded failure to adopt the protocol. Round 2 approved with one minor (adoption and its event in one `try`) and one nit (unknown token counts), both fixed in the H1-2c PR. | 0.00 (no live LLM calls) |
| 2026-10-19 17:30 | #29 H1-2c `literate run scoping`, `literate edit scoping` | #32 | 2 | Round 1 major: two `--questions` files with the same name silently replaced each other; lists are now name-checked and compared with `files/` before anything is written. Also: names validated in the first pass, `RuntimeConfigError` moved to `runtime.base` so the CLI turns only configuration errors into exit 2. Round 2 approved with one minor (case-insensitive name clashes in the store), deferred to #34. | 0.00 (no live LLM calls) |
| 2026-10-19 18:10 | #31 H1-3 project chat | #35 | 2 | Round 1 major: the chat could propose actions the state machine or the CLI would refuse (a `run` while the draft awaited review); the output schema is now built per turn from the checkpoint and status. Also: no orphan chat message when the brief is missing. Round 2 approved with two nits (`--request=` form for values starting with `-`, docstrings), folded into H2-1a. H1 (scoping) is complete. | 0.00 (no live LLM calls) |

## Lead notes

- 2026-10-18: PR #4 (H0-2) is about 1,200 changed lines against the ~600 guideline in AGENTS §2. The
  store is one class whose guarantees only make sense together, and about half the diff is tests and
  docs; splitting it would have produced a PR that could not be reviewed against SPEC §3.1 as a whole.
  Later issues are sized to the guideline (the stage machine and the runtime are separate items).

- 2026-10-19: PR #11 (H0-5) is about 960 changed lines, again over the ~600 guideline; fixtures and
  the adapter tests are most of it. H0-6 (tool registry) is being split so the registry and the read
  tools are separate issues.

## Preflight

**2026-10-18 21:20 (session 1) — successful.**
- Tools: `git` 2.50.1, `gh` 2.x authenticated as `daniel-stephens` (scopes: repo, workflow), `node` 24.17,
  `npm` 11.13, `claude` 2.1.301. `codex` is not installed, so Claude Code reviews as a fresh
  non-interactive process (`BUILDER=claude`, reviewer falls back to `claude`). `uv` is not installed
  system-wide; `make setup` installs it into `.venv` with pip.
- Python: the default `python3` is 3.8.1; `make setup` uses Homebrew `python3.12` (3.12.11).
- `scripts/review.sh` flags (`-p`, `--allowedTools`, `--add-dir`) verified against `claude --help`.
- Repository: `git init -b main`, scaffold committed, `gh repo create Literate --private --source . --push`
  → https://github.com/daniel-stephens/Literate. Labels and milestones H0–H5 created.
- Prototype found at `../LiteratureAgent/` (absolute: `/Users/danielstephens/Desktop/LiteratureAgent`),
  read-only. Its `.env` was copied to `./.env` (git-ignored); `OPENAI_API_KEY` is set. `ANTHROPIC_API_KEY`
  is not available. Benchmark PDFs: 9 files, 46 MB, in `../LiteratureAgent/media/documents/`.

## Run summaries

_None yet._
