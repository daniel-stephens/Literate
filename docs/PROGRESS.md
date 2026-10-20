# Progress

Newest run summary first. The Lead appends a line after every merged PR (AGENTS.md §2, step 7) and writes
an end-of-run summary before stopping (AGENTS.md §9).

## Merged PRs

Older rows: `docs/progress-archive.md`.

| When | Issue | PR | Review rounds | Notes | Cost so far (USD) |
|---|---|---|---|---|---|
| 2026-10-20 01:07Z | #80 H3-2b calibration sample, agreement, Cohen's kappa | #83 | 1 | Approved in round 1 with two minors folded into H3-2c (a falsy labels criterion read as `manual`; a prefix-of-shuffle sample that reshuffles when one paper is added, which would matter once approval depends on it, so it is now a per-paper hash order) and two nits. Lesson: a seeded sample that gates something must be stable per item, not per list. | 0.00 (no live LLM calls) |
| 2026-10-20 01:14Z | #82 H3-2c calibration first, approval requires the bundle's human checks | #84 | 1 | Approved in round 1 with three minors folded into H3-3 (name the open sample papers, a CLI case with checks due, write down that an earlier label counts as a check) and two nits (one fixed, one declined). Lesson: a refusal message should say which items block, not only how many. | 0.00 (no live LLM calls) |
| 2026-10-20 01:20Z | #85 H3-3 shared decision record, bulk confirm, manual filter path | #86 | 1 | Approved in round 1 with two minors folded into H4-1a (the manual submit let an agent id through; duplicate ids in `confirm` were recorded twice) and two nits. While building it I found that `confirm` skipped its id check when every paper was skipped; it now checks first. H3 (filter) is complete. Lesson: check who is acting before deciding there is nothing to do. | 0.00 (no live LLM calls) |
| 2026-10-20 01:29Z | #87 H4-1a quote check | #88 | 1 | Approved in round 1 with three minors: a soft hyphen at a line break split words; quotes across a page break were matched only when they started on the cited page; and the issue criterion for an out-of-range page was reinterpreted without saying so (the issue was corrected). Plus three nits, folded into H4-1b. I also claimed a timing figure without measuring it and posted a correction. Lesson: measure before quoting a number in a reply. | 0.00 (no live LLM calls) |
| 2026-10-20 01:37Z | #89 H4-1b review agent for one paper | #90 | 1 | Approved in round 1 with three minors (an untested no-protocol refusal, Python-only number forms accepted, the eval's quote-check rate needing to be over found answers) and two nits, folded into H4-1c. Lesson: when a new record shape changes a metric's denominator, write it down where the metric is defined. | 0.00 (no live LLM calls) |
| 2026-10-20 01:46Z | #91 H4-1c review run, submission, CLI | #92 | 1 | Approved in round 1 with three minors folded into H4-2a (the auto check counted excluded papers' stale quotes, `show` and the run judged "unanswered" differently, repeated log reads) and two nits. Lesson: every view of the same state should share one helper, or they drift apart. | 0.00 (no live LLM calls) |
| 2026-10-20 02:00Z | #93 H4-2a people's answers and review notes | #94 | 2 | Round 1 major: a person's own answer with a made-up quote became the final answer, and the `auto` check only looked at agent answers, so `auto` could approve it. The check now covers final answers. Minors fixed: verify only included papers, `show` unanswered from the final record; notes are allowed at any checkpoint on purpose. Round 2 approved with a minor and a nit, folded into H4-2b, where a correction clears the agent's `not_found`. Lesson: when a new path writes the same kind of record, every existing gate on that record must see it. | 0.00 (no live LLM calls) |
| 2026-10-20 02:21Z | #95 H4-2b review calibration, approval gate, manual review path | #96 | 1 | Approved in round 1 with four minors (a mixed manual review could get stuck; a failing sample paper held up the rest without saying so; an event written inside a gate; an undocumented gate) and three nits, folded into H4-3b. Lesson: when a gate can refuse forever, test the way out. | 0.00 (no live LLM calls) |
| 2026-10-20 02:21Z | #97 H4-3a synthesis document, citation checks, report | #98 | 2 | Round 1 major: raw HTML from paper metadata or agent text rendered in the report; `&`, `<` and `>` are now entities. Minors fixed: a duplicate DECISIONS row left by my keep-both conflict resolution, a CommonMark list escape, every question in the evidence appendix, the after-duplicates count, colliding citation keys tested. Round 2 approved with two nits, folded into H4-3b. Lesson: escaping Markdown is not enough when the renderer also takes HTML, and a keep-both resolution can duplicate a row that was meanwhile changed. | 0.00 (no live LLM calls) |
| 2026-10-20 03:06Z | #99 H4-3b synthesis agent run, report versions, CLI | #100 | 2 | Round 1 major: `data_text` neutralised only `<paper>`, so `</papers>` in a title or note could close the synthesis data block; any paper/papers/report tag is now neutralised and the previous report has its own block. Minors fixed: a per-question share of the input cap, the report left behind by a failed submit named, a max-turns test, the sample reads fewer pages. Round 2 approved with a minor and two nits, folded into H4-4b. I wrongly told the reviewer one nit was already fixed (my edit had not applied after reformatting) and posted a correction. Lesson: check that an edit applied before claiming it, and generalise an escape to every tag the prompt uses. | 0.00 (no live LLM calls) |
| 2026-10-20 03:13Z | #101 H4-4b PRISMA counts and diagram, `literate export`, export on sign-off | #102 | 1 | Approved in round 1 with three minors (a positive `with_answers` case, an export write failure printed a traceback, no box for papers awaiting screening) and two nits, folded into H4-5a. Lesson: a diagram whose boxes do not add up must show the missing box. | 0.00 (no live LLM calls) |
| 2026-10-20 03:29Z | #103 H4-5a evaluation harness and metrics | #104 | 2 | Round 1 major: the stop-on-failure paths (invalid output, budget mid-run, a stopped CLI run) had no tests; added. Minors fixed: labels checked before anything is created (`criterion: manual`), only the sample and failed quotes verified by the stand-in, ingest's paper id, a result per slug, a preflight that builds the runtime before the project. Round 2 approved with a weak test and two nits, folded into H4-5b. Lesson: a harness that stops early needs a test for each way it stops. | 0.00 (no live LLM calls) |
| 2026-10-20 03:38Z | #105 H4-5b provisional labels, `make eval`, key redaction, first live run | #107 | 1 | The live run stopped at the first call: the OpenAI key in `.env` is rejected (401); its echo starts `ssk-`, so the key seems to carry a stray leading `s` (#106 for a person). The first result held a masked key fragment and was deleted before publishing, and `redact_secrets` was added; my own test briefly held the key's last 4 characters before an amend. Approved in round 1 with two minors and two nits, folded into H5-1a. Lesson: grep the diff for key-like strings before every push. | 0.00 (two live attempts, both rejected at the first call) |
| 2026-10-20 03:49Z | #108 H5-1a shared checkpoint views for the CLI and the API | #109 | 2 | The show code moved from `cli.py` to `core.views` with an `ast` pass; the API now shows every checkpoint as `show --json` does. Round 1 major: the equality test compared mostly empty views; it now uses real data at every stage. Also fixed: the UI labelled every document 'Brief' and hid a view's facts. Round 2 approved with a nit for H5-2. Lesson: an equality test over empty data proves nothing about the encoders. | 0.00 |
| 2026-10-20 03:58Z | #110 H5-1b API run routes, approve-queries | #111 | 2 | Round 1 major: the refusal of a run over a draft awaiting review had no test; added, with the approved case and job-event checks; the scoping job now shares `start_job`. Round 2 approved with a nit, folded into H5-1c. Lesson: a guard named in a criterion needs its own failing case. | 0.00 |

## Lead notes

- 2026-10-20: **Live eval blocked: the OpenAI key in `.env` is rejected (HTTP 401 `invalid_api_key`).** Two live runs
  (`eval-benchmarks-live1`, `-live2`) stopped at the first scoping call; $0.00 was spent. The first run's
  result held a masked fragment of the key from OpenAI's error and was deleted unpublished, together with its
  local project; `redact_secrets` now strips such text. The committed result
  (`eval/results/2026-10-20-eval-benchmarks-live2.json`) records the failure. A human must put a valid
  `OPENAI_API_KEY` in `.env` and run `make eval`; the harness and labels are ready.

- 2026-10-20: PR for H4-1b (#89) is about 750 changed lines, about 310 of them tests. The answer
  checks and the stage that is their only caller are reviewed together, as with H3-1a; the #88
  follow-ups add about 50. H4-1c (the review run and CLI) is sized to the guideline.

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
