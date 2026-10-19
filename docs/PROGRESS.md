# Progress

Newest run summary first. The Lead appends a line after every merged PR (AGENTS.md §2, step 7) and writes
an end-of-run summary before stopping (AGENTS.md §9).

## Merged PRs

Older rows: `docs/progress-archive.md`.

| When | Issue | PR | Review rounds | Notes | Cost so far (USD) |
|---|---|---|---|---|---|
| 2026-10-19 13:45 | #18 H0-8 CLI skeleton | #19 | 3 | Round 1 approved with four minors and four nits, all fixed (bundle nested under `settings` in `show`, stripped `--by`, blank `--name` refused, raw spend in JSON). Round 2 first failed on a reviewer usage limit and was re-run (APPROVE, one nit: strip approver ids in the machine, fixed in #22). Round 3 only re-approved a rebase over the #21 chore (CHANGELOG conflict). Lesson: a rebase changes the head commit, so the verdict has to be re-run; open stacked PRs only once their base has merged. | 0.00 (no live LLM calls) |
| 2026-10-19 14:40 | #25 chore: review.sh runs make check | #26 | 2 | The reviewer's tool sandbox refused `make check` in two rounds of PR #24 (it ran a piped or `cd`-prefixed variant the allowlist does not match), so the script now runs the check itself and hands over the log. Round 1 approved with one minor (log missing without a Makefile) and two nits, fixed; round 2 approved with one nit, folded into PR #24. | 0.00 (no live LLM calls) |
| 2026-10-19 15:00 | #22 H1-1 project brief, ProjectFlow, build_task | #24 | 3 | Rounds 1 and 2 could not run `make check` in the reviewer's sandbox (fixed by #26). Round 1: refuse `## ` heading lines in a section body, record a recreated brief, single trailing newline. Round 2: refuse non-printable approver ids. Round 3 approved with one minor (a project name could forge a brief heading), fixed in the H1-2a PR. Lesson: anything written into a Markdown document with fixed headings must be kept to one line. | 0.00 (no live LLM calls) |
| 2026-10-19 15:50 | #23 H1-2a protocol document | #28 | 2 | Round 1 major: the agent's output schema accepted questions the model refuses (one category, categories on a yes/no question, blank text), so a run would complete and only fail afterwards; questions are now `anyOf` two shapes, all text is non-blank in schema and model, categories bounded in both. Round 2 approved with one nit (comment linking the two rules), folded into H1-2b. Lesson: the runtime validates only the schema, so the schema must be at least as strict as the model. | 0.00 (no live LLM calls) |
| 2026-10-19 16:40 | #27 H1-2b scoping agent | #30 | 2 | Round 1 approved with four minors and two nits, all fixed: a tool-error test that did not check the error, no `agent.run` record or spend when the runtime raised, question lists shown twice, an unrecorded failure to adopt the protocol. Round 2 approved with one minor (adoption and its event in one `try`) and one nit (unknown token counts), both fixed in the H1-2c PR. | 0.00 (no live LLM calls) |
| 2026-10-19 17:30 | #29 H1-2c `literate run scoping`, `literate edit scoping` | #32 | 2 | Round 1 major: two `--questions` files with the same name silently replaced each other; lists are now name-checked and compared with `files/` before anything is written. Also: names validated in the first pass, `RuntimeConfigError` moved to `runtime.base` so the CLI turns only configuration errors into exit 2. Round 2 approved with one minor (case-insensitive name clashes in the store), deferred to #34. | 0.00 (no live LLM calls) |
| 2026-10-19 18:10 | #31 H1-3 project chat | #35 | 2 | Round 1 major: the chat could propose actions the state machine or the CLI would refuse (a `run` while the draft awaited review); the output schema is now built per turn from the checkpoint and status. Also: no orphan chat message when the brief is missing. Round 2 approved with two nits (`--request=` form for values starting with `-`, docstrings), folded into H2-1a. H1 (scoping) is complete. | 0.00 (no live LLM calls) |
| 2026-10-19 18:55 | #33 H2-1a PDF ingestion | #37 | 2 | Round 1 approved with four minors and a nit: titles invented from the abstract or the author line, failures after extraction not recorded, encryption detected only by message text, a stray doc fragment. Round 2 approved with two minors (a title starting with "Abstract", a Title Case title with "and"), folded into H2-1b. Lesson: heuristics must prefer no answer to a wrong one, and each rule needs a counter-example test. | 0.00 (no live LLM calls) |
| 2026-10-19 19:45 | #36 H2-1b `literate upload`, ingestion jobs | #40 | 3 | Round 1 approved with three minors (a job's store writes could interleave with `job.queued` from the caller's thread; case-only name clashes lost a paper on macOS; a CLI test) and two nits, all fixed. Round 2 approved with one minor (`job.failed` missing after `SystemExit`), fixed together with a rebase over the owner's backlog chore #39; round 3 approved with one nit, folded into H1-4a. The owner moved H1-4/H1-5 (scoping API and web UI) ahead of the rest of H2. | 0.00 (no live LLM calls) |
| 2026-10-19 21:05 | #42 H1-4a scoping API | #43 | 3 | Round 1 major: FastAPI runs routes on a thread pool, so two approvals could both pass the machine's check; write routes now hold a per-project lock (a barrier test fails without it). Round 2 major: an unlocked status read with a stale cached `project.yaml` could write `protocol_version` back to 0 after an approval; `update_meta` now merges into the file as on disk under a process lock, and status takes the project lock. Round 3 approved with a minor and a nit, folded into H1-4b. Lesson: the first multi-threaded caller turns every cached read-modify-write into a race; fix it in the store, not only in the caller. | 0.00 (no live LLM calls) |
| 2026-10-19 22:10 | #44 H1-4b API: scoping run as a job, chat | #45 | 2 | Round 1 approved with four minors: the busy flag was released before `job.done` (now `JobRunner.submit(on_finish=)`), a `ValueError` from a chat turn became a 422, an untested refusal, and job ids that restart with the server (deferred to #47). Round 2 approved with two minors about the window between the stored outcome and the released flag, moved to H1-5b where the UI waits on jobs. | 0.00 (no live LLM calls) |
| 2026-10-19 22:55 | #46 H1-5a web UI scaffold and stage view | #48 | 1 | First frontend PR: React 19, Vite 8, TypeScript 6.0 (typescript-eslint does not support 7 yet), Vitest 5; `make check` and CI run the UI's lint, build and tests. Approved in round 1 with three minors and two nits (Node version too low in the docs, the editor staying open after a decision, a malformed URL hash), folded into H1-5b. | 0.00 (no live LLM calls) |
| 2026-10-19 23:40 | #49 H1-5b web UI: chat panel, run button, live updates | #51 | 2 | Round 1 major: `agent.run` was recorded before the chat reply, so a panel reloading on it missed the reply; it is now the turn's last write. Also: run failures kept apart from load errors, polling tolerates blips, a reload when the event stream opens. Round 2 approved with a minor (`agent.run` must survive a failed chat write) and a nit (overlapping polls), folded into H2-2. H1 (scoping with API and web UI) is complete. | 0.00 (no live LLM calls) |
| 2026-10-19 19:22Z | #41 H2-2 connector interface, arXiv, PubMed | #52 | 2 | Round 1 major: the arXiv DOI and PubMed PMC fields named in the issue had no test because the recorded fixtures lacked them; inline-XML tests added. Minors fixed: non-list ESearch `idlist`, a `FACTORIES` table so the skip path is testable, `close()` on connectors, a test that job polls never overlap. Round 2 approved with a minor (close built connectors if a factory raises) and a nit, folded into H2-3a. Lesson: when a recorded fixture lacks a field the issue names, add a small inline fixture for it. | 0.00 (no live LLM calls) |
| 2026-10-19 19:45Z | #53 H2-3a OpenAlex, Semantic Scholar, Crossref | #54 | 1 | Approved in round 1 with four minors and two nits, folded into H2-3b: OpenAlex PDF only from an open-access location, untested `ARXIV:`/bare-id `get`, `path_id` let `..` reach another endpoint, DOI case across sources (DECISIONS row; H2-5 casefolds), `Retry-After`, a string Crossref title. Semantic Scholar without a key needed four tries 20 s apart to record one answer. | 0.00 (no live LLM calls) |
| 2026-10-19 20:05Z | #55 H2-3b IEEE Xplore, Scopus; ACM unavailable | #57 | 1 | The database keys in `.env` turned out to be empty, so the IEEE/Scopus success fixtures are synthetic (marked; to be re-recorded) and only the rejection bodies are real; ACM has no public search API and is always skipped with a reason. Approved in round 1 with two minors and two nits, folded into H2-4a: encoded keys and httpx2 INFO logging could still leak the IEEE key, Scopus `get` took any `http…` id as a DOI, a duplicate DECISIONS row. Lesson: check a credential is non-empty before reading an API rejection as "key invalid". | 0.00 (no live LLM calls) |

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
