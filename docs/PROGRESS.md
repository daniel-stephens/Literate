# Progress

Newest run summary first. The Lead appends a line after every merged PR (AGENTS.md §2, step 7) and writes
an end-of-run summary before stopping (AGENTS.md §9).

## Merged PRs

Older rows: `docs/progress-archive.md`.

| When | Issue | PR | Review rounds | Notes | Cost so far (USD) |
|---|---|---|---|---|---|
| 2026-10-20 03:38Z | #105 H4-5b provisional labels, `make eval`, key redaction, first live run | #107 | 1 | The live run stopped at the first call: the OpenAI key in `.env` is rejected (401); its echo starts `ssk-`, so the key seems to carry a stray leading `s` (#106 for a person). The first result held a masked key fragment and was deleted before publishing, and `redact_secrets` was added; my own test briefly held the key's last 4 characters before an amend. Approved in round 1 with two minors and two nits, folded into H5-1a. Lesson: grep the diff for key-like strings before every push. | 0.00 (two live attempts, both rejected at the first call) |
| 2026-10-20 03:49Z | #108 H5-1a shared checkpoint views for the CLI and the API | #109 | 2 | The show code moved from `cli.py` to `core.views` with an `ast` pass; the API now shows every checkpoint as `show --json` does. Round 1 major: the equality test compared mostly empty views; it now uses real data at every stage. Also fixed: the UI labelled every document 'Brief' and hid a view's facts. Round 2 approved with a nit for H5-2. Lesson: an equality test over empty data proves nothing about the encoders. | 0.00 |
| 2026-10-20 03:58Z | #110 H5-1b API run routes, approve-queries | #111 | 2 | Round 1 major: the refusal of a run over a draft awaiting review had no test; added, with the approved case and job-event checks; the scoping job now shares `start_job`. Round 2 approved with a nit, folded into H5-1c. Lesson: a guard named in a criterion needs its own failing case. | 0.00 |
| 2026-10-20 04:04Z | #112 H5-1c API routes for the person's operations | #113 | 1 | Approved in round 1 with four minors (upload's id refusal 409 against the 422 criterion, the size cap checked after reading the whole body, the busy and refusal tests not covering every route) and a nit, folded into H5-6. Every CLI operation now has an API route (H5-1 done). Lesson: a size cap must stop the read, not check it afterwards. | 0.00 |
| 2026-10-20 04:12Z | #114 H5-6 docs: quick start, extending guide, architecture map | #115 | 1 | Approved in round 1 with two minors (the chunked upload cap untested; a second buffer copy) and two nits, folded into H5-5a. `tests/test_docs.py` imports every code name the docs cite. Lesson: a doc that names code should be tested like code. | 0.00 |
| 2026-10-20 04:18Z | #116 H5-5a MCP server for stage tools | #117 | 1 | `mcp` 2.x needs pydantic ≥ 2.12, so `mcp==1.30.0` is pinned against the repo's pydantic 2.11.7. Approved in round 1 with two minors (output validation and `SUBMIT_TOOL` duplicated; a reserved-name test that checked nothing) and two nits, folded into H5-5b. Lesson: check a new dependency's own pins before installing; the resolver will quietly move shared packages. | 0.00 |
| 2026-10-20 04:24Z | #118 H5-5b claude_agent_sdk runtime | #119 | 1 | Approved in round 1 with five minors (an SDK-side error classed as invalid output; tool calls on the event loop; no cost entry when the SDK raises; a one-sided cost test; roles dropped from the prompt) and two nits (a stale docstring; the SDK wants streaming input for in-process MCP tools), all folded into H5-5c. Lesson: when one adapter fixes a pattern (tool calls off the event loop in #117), check its siblings in the same PR. | 0.00 |
| 2026-10-20 04:33Z | #120 H5-5c codex runtime | #121 | 1 | Approved in round 1 with three minors (a timed-out run not charged; `max_turns` ignored without saying so; the MCP server could outlive a killed Codex) and two nits (the runner signature differs from the issue; 785 lines, over the guideline), deferred to #122. The store-writer guard caught the adapter's temporary schema file before review. Lesson: keep the previous round's follow-ups out of a PR that is already near the size limit. | 0.00 |
| 2026-10-20 04:40Z | #122 TD-5 codex timeout cost, process group, max_turns | #123 | 1 | Approved in round 1 with two minors (an unbounded drain after the group kill; `turn.completed` is per prompt, so the turn count meant little) and two nits, deferred to #124. Lesson: test process-tree handling with real short-lived processes; a fake runner cannot show a grandchild outliving its parent. | 0.00 |
| 2026-10-20 04:50Z | #124 TD-6 codex runner drain bound, group kill on every exit, turn measure | #125 | 2 | Round 1 approved with one minor (the drain test did not prove the drain path ran or check the partial output) and two nits, all fixed in the PR. Round 2: a nit on the PR text. Lesson: a test of a timing bound must also assert the slow path was taken, or a fast machine passes it for the wrong reason. | 0.00 |
| 2026-10-20 05:02Z | #5 TD-1 ProjectStore hardening (PR #4 R3-1 to R3-4) | #126 | 2 | Before review I changed the shared file mode from 0644 to 0600, since project files hold the person's notes. Round 1 (approved) found a descriptor leak if `fchmod` fails and logs left at 0644; both fixed in the PR. Round 2: a doc nit, fixed in #34's PR. Lesson: a claim like "every file" in docs invites the reviewer to find the exception; list what it covers. | 0.00 |
| 2026-10-20 05:10Z | #34 TD-2 names that differ only in case | #127 | 1 | Approved in round 1 with three nits, all declined with reasons (question lists are refused, not remapped; `casefold` is stricter than APFS, which is the safe side; `add_file` has no concurrent callers). Before review I caught that the new refusal would also stop the exact name replacing itself beside a case variant. Lesson: when adding a refusal, test that the allowed path next to it still works. | 0.00 |
| 2026-10-20 05:26Z | #47 TD-3 job ids unique across restarts and runners; a stage per job | #128 | 3 | Round 1 (approved): ids could still collide between two runners submitting at once, so I added a per-project submit lock and a test that fails without it. Round 2 (approved) showed a flaky failure in merged TD-6 code: macOS EPERM from `killpg` on a group of zombies, fixed here. Round 3 approved with two nits, deferred to #129. Lesson: gate the push on `make check` in a chained command; a `;` let a red run reach the reviewer. | 0.00 |
| 2026-10-20 05:41Z | #129 TD-7 kill the codex leader directly on a timeout | #130 | 2 | Round 1 (approved): a comment that no longer matched the code; fixed. Round 2 clean. Lesson: when code is added to cover a case a comment called impossible, update the comment in the same change. | 0.00 |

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
