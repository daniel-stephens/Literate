# Progress

Newest run summary first. The Lead appends a line after every merged PR (AGENTS.md §2, step 7) and writes
an end-of-run summary before stopping (AGENTS.md §9).

## Merged PRs

Older rows: `docs/progress-archive.md`.

| When | Issue | PR | Review rounds | Notes | Cost so far (USD) |
|---|---|---|---|---|---|
| 2026-10-19 18:55 | #33 H2-1a PDF ingestion | #37 | 2 | Round 1 approved with four minors and a nit: titles invented from the abstract or the author line, failures after extraction not recorded, encryption detected only by message text, a stray doc fragment. Round 2 approved with two minors (a title starting with "Abstract", a Title Case title with "and"), folded into H2-1b. Lesson: heuristics must prefer no answer to a wrong one, and each rule needs a counter-example test. | 0.00 (no live LLM calls) |
| 2026-10-19 19:45 | #36 H2-1b `literate upload`, ingestion jobs | #40 | 3 | Round 1 approved with three minors (a job's store writes could interleave with `job.queued` from the caller's thread; case-only name clashes lost a paper on macOS; a CLI test) and two nits, all fixed. Round 2 approved with one minor (`job.failed` missing after `SystemExit`), fixed together with a rebase over the owner's backlog chore #39; round 3 approved with one nit, folded into H1-4a. The owner moved H1-4/H1-5 (scoping API and web UI) ahead of the rest of H2. | 0.00 (no live LLM calls) |
| 2026-10-19 21:05 | #42 H1-4a scoping API | #43 | 3 | Round 1 major: FastAPI runs routes on a thread pool, so two approvals could both pass the machine's check; write routes now hold a per-project lock (a barrier test fails without it). Round 2 major: an unlocked status read with a stale cached `project.yaml` could write `protocol_version` back to 0 after an approval; `update_meta` now merges into the file as on disk under a process lock, and status takes the project lock. Round 3 approved with a minor and a nit, folded into H1-4b. Lesson: the first multi-threaded caller turns every cached read-modify-write into a race; fix it in the store, not only in the caller. | 0.00 (no live LLM calls) |
| 2026-10-19 22:10 | #44 H1-4b API: scoping run as a job, chat | #45 | 2 | Round 1 approved with four minors: the busy flag was released before `job.done` (now `JobRunner.submit(on_finish=)`), a `ValueError` from a chat turn became a 422, an untested refusal, and job ids that restart with the server (deferred to #47). Round 2 approved with two minors about the window between the stored outcome and the released flag, moved to H1-5b where the UI waits on jobs. | 0.00 (no live LLM calls) |
| 2026-10-19 22:55 | #46 H1-5a web UI scaffold and stage view | #48 | 1 | First frontend PR: React 19, Vite 8, TypeScript 6.0 (typescript-eslint does not support 7 yet), Vitest 5; `make check` and CI run the UI's lint, build and tests. Approved in round 1 with three minors and two nits (Node version too low in the docs, the editor staying open after a decision, a malformed URL hash), folded into H1-5b. | 0.00 (no live LLM calls) |
| 2026-10-19 23:40 | #49 H1-5b web UI: chat panel, run button, live updates | #51 | 2 | Round 1 major: `agent.run` was recorded before the chat reply, so a panel reloading on it missed the reply; it is now the turn's last write. Also: run failures kept apart from load errors, polling tolerates blips, a reload when the event stream opens. Round 2 approved with a minor (`agent.run` must survive a failed chat write) and a nit (overlapping polls), folded into H2-2. H1 (scoping with API and web UI) is complete. | 0.00 (no live LLM calls) |
| 2026-10-19 19:22Z | #41 H2-2 connector interface, arXiv, PubMed | #52 | 2 | Round 1 major: the arXiv DOI and PubMed PMC fields named in the issue had no test because the recorded fixtures lacked them; inline-XML tests added. Minors fixed: non-list ESearch `idlist`, a `FACTORIES` table so the skip path is testable, `close()` on connectors, a test that job polls never overlap. Round 2 approved with a minor (close built connectors if a factory raises) and a nit, folded into H2-3a. Lesson: when a recorded fixture lacks a field the issue names, add a small inline fixture for it. | 0.00 (no live LLM calls) |
| 2026-10-19 19:45Z | #53 H2-3a OpenAlex, Semantic Scholar, Crossref | #54 | 1 | Approved in round 1 with four minors and two nits, folded into H2-3b: OpenAlex PDF only from an open-access location, untested `ARXIV:`/bare-id `get`, `path_id` let `..` reach another endpoint, DOI case across sources (DECISIONS row; H2-5 casefolds), `Retry-After`, a string Crossref title. Semantic Scholar without a key needed four tries 20 s apart to record one answer. | 0.00 (no live LLM calls) |
| 2026-10-19 20:05Z | #55 H2-3b IEEE Xplore, Scopus; ACM unavailable | #57 | 1 | The database keys in `.env` turned out to be empty, so the IEEE/Scopus success fixtures are synthetic (marked; to be re-recorded) and only the rejection bodies are real; ACM has no public search API and is always skipped with a reason. Approved in round 1 with two minors and two nits, folded into H2-4a: encoded keys and httpx2 INFO logging could still leak the IEEE key, Scopus `get` took any `http…` id as a DOI, a duplicate DECISIONS row. Lesson: check a credential is non-empty before reading an API rejection as "key invalid". | 0.00 (no live LLM calls) |
| 2026-10-19 21:10Z | #58 H2-4a `search_database`, hit totals | #59 | 2 | Approved in round 1 with two minors (an unexpected exception or a same-second id could lose a pilot record) and a nit, folded into H2-4b. The owner's #56 (H5-4) merged first; my merge was refused and the branch deletion that followed closed the PR. Recovered by pushing the old head, reopening and force-pushing the rebase; round 2 re-approved the rebase. Lesson: confirm `state == MERGED` before deleting a branch. | 0.00 (no live LLM calls) |
| 2026-10-19 22:00Z | #61 H2-4b query agent and checked query plan | #63 | 2 | Round 1 major: after a send-back the agent was asked to revise a plan it could not read (no tool reads `searches/`); the first message now holds the latest plan with its checks. Minors fixed: a broken factory left the checkpoint drafting, failures after the agent were not recorded, generic titles inflated recall (four-word minimum). Round 2 approved with a minor and a nit, folded into H2-4c. Lesson: when an agent revises a draft, test that the draft is in what the agent can see, not only that the notes are. | 0.00 (no live LLM calls) |
| 2026-10-19 23:00Z | #64 H2-4c approve queries, full runs, results; gather.search CLI | #65 | 3 | Round 1 major: after a send-back, a crashed agent run left the old approval looking current, so the rejected results could be resubmitted and approved; a later `send_back` now voids the queries approval. Also fixed: failures before submit fail the checkpoint and resume (retrying failed runs), agent flags refused for searches. Round 2 approved with a nit; round 3 re-approved a rebase over the owner's #62. Lesson: any "is this approval current?" check must look for later events that revoke it. | 0.00 (no live LLM calls) |
| 2026-10-19 23:40Z | #66 H2-5 deduplication, PRISMA identification | #68 | 1 | Approved in round 1 with three minors and three nits. A repeated merge would double-count in `identification`, an upload duplicate was untested, and a label and an invariant needed fixing; these were folded into H2-6a. A failed merge cannot be recovered yet, and arXiv vs published DOIs stay separate: deferred to #69. Lesson: counts derived from events must say which event counts when the same thing is recorded twice. | 0.00 (no live LLM calls) |
| 2026-10-20 00:20Z | #67 H2-6a citation lookups, fetch tools | #70 | 1 | Approved in round 1 with two minors and two nits, folded into H2-6b: the 50 cap was enforced only by the tool schema, an unknown DOI stopped the arXiv fallback, arXiv version suffixes, a description. Recording fixtures: OpenAlex has no reference lists for most arXiv preprints, and S2 did not resolve a Nature DOI, so the two sources use different seed papers. | 0.00 (no live LLM calls) |
| 2026-10-20 00:29Z | #71 H2-6b snowball candidates and agent selection | #72 | 2 | Round 1 hit a usage limit and was re-run. Round 1 major: when every lookup failed, the run still submitted a successful "0 new candidates" draft. Drafts now count lookups by status; an all-failed run fails the checkpoint, while an all-skipped run (no resolvable ids) is submitted as `no_lookups` so the checkpoint is not a dead end. Minors fixed: `limit` checked first, abstracts from the merged record. Round 2 approved with a wording nit, folded into H2-6c. Lesson: an empty result must say whether anything was actually looked up. | 0.00 (no live LLM calls) |
| 2026-10-20 00:38Z | #73 H2-6c snowball approval merge, citation-searching counts, CLI | #74 | 2 | Round 1 approved with a minor: re-deduplicating the selection without the library could fold a selected id into another record and drop it silently. Now resolved through the merge map, and an id found in no lookup fails loudly (`papers.failed`). Plus a nit (explicit PRISMA merge key). Round 2 approved with no findings. H2 (gather) is complete. Lesson: when code re-derives a result an earlier step computed, every input must still map to an output or fail loudly. | 0.00 (no live LLM calls) |

## Lead notes

- 2026-10-20: PR for H3-1a (#75) is about 700 changed lines, about half of them tests; the
  checklist rule and the one-paper agent are reviewed together because the agent's output has no
  meaning without the rule. H3-1b (#76) holds the library run and the CLI.

- 2026-10-19: PR #63 (H2-4b) was about 1,230 changed lines. The plan model, the agent and the code
  that checks the plan were kept together because the model has no writer without the other two.
  H2-4c was sized against the guideline.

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
