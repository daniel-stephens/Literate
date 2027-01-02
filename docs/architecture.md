# Architecture notes

Sections, in the order the code was built. By pipeline stage: the store, machine, runtimes and tools
come first; then scoping, gather (ingestion, connectors, search, dedupe, snowball), filter, review,
synthesis and exports; then the eval, views and API routes.

**Search steps taken out (#973, 2026-12-28, the owner's request).** `stages/search.py`,
`stages/snowball.py`, `tools/search_tools.py` and `tools/snowball_tools.py` were deleted with their
jobs, routes and CLI commands (`approve-queries`, `gather.searches`, `gather.edit_queries`, `PUT
…/gather.search/plan`, `POST …/gather.search/approve-queries`); the code is in git history before
#973. The checkpoint names stay in the stage machine so old projects' events replay:
`ProjectFlow.approve("gather.upload")` always closes `gather.search` and `gather.snowball` as skipped
(`_skip_searching`, a `gather.skipped` event with `literate.core.flow.SEARCH_REMOVED`) and refuses an
empty library; `require_searching` refuses running either step with that reason (CLI exit 2, API
409). The status and `GET /config` keep `search`, always
`false`, for the web; `search_env` is gone. What old projects stored is read as before: query plans
(`query_plan`), full and lookup runs, merges, snowball drafts, the PRISMA identification, the search
strategy and checklist exports, and the checkpoint views. The sections below on pilot searches,
the query agent, approving queries and snowballing describe that code as it was, for reading those
records; `tests/fixtures/searched/` is such a project.

**Connectors taken out (#974, 2026-12-28, the owner's request).** The `literate.connectors`
package, `POST /config/connectors/check`, the `LITERATE_SEARCH` switch, Scoping's pilot searches
(explore drafts directions with their suggested query and runs none) and the search evals
(`literate.eval_search`, `literate.eval_replication`, `make eval-search`, `make eval-replication`)
were deleted; the code is in git history at `8388c695`. `strip_doi` moved to
`literate.core.dedupe`. Nothing calls a bibliographic database: `GET /api/data-use`'s `search` is
always `{"enabled": false, "databases": [], "note": …}` saying no paper data and no query goes to
any database. Kept for the web until #978: `GET /config`'s `connectors` (always `[]`) and `search`
(always `false`), and the review config's `databases` (always `null`; a stored value is read and
ignored, with no migration). A direction stored with a pilot still loads with it. The sections on
connectors and the search evals below describe the code as it was.

- Project store (`literate.core.store`, H0-2)
- Stage machine (`literate.core.machine`, H0-3)
- Runtime contract, fake runtime and cost tracker (`literate.runtime`, H0-4)
- The `openai` runtime (`literate.runtime.openai_adapter`, H0-5)
- The `anthropic` runtime (`literate.runtime.anthropic_adapter`, H5-4)
- Tool registry and allowlists (`literate.tools`, H0-6a)
- The read tools (`literate.tools.read_tools`, `literate.tools.textsearch`, H0-6b)
- Settings bundles (`literate.core.review_types`, H0-7)
- Command line (`literate.cli`, H0-8)
- Brief, project flow and task builder (`literate.core.brief`, `literate.core.flow`, `literate.stages.base`, H1-1)
- Protocol document (`literate.core.protocol`, H1-2a)
- Scoping agent (`literate.stages.scoping`, H1-2b)
- Project chat (`literate.stages.chat`, H1-3)
- Ingestion (`literate.ingest`, H2-1a)
- Uploads and background jobs (`literate.core.jobs`, `literate.ingest.upload`, H2-1b)
- HTTP API (`literate.api`, H1-4a; on Django since H10)
- Web UI (`web/`, H1-5a)
- Connectors (`literate.connectors`, H2-2) (taken out, #974)
- Pilot searches (`literate.tools.search_tools`, H2-4a) (taken out, #973)
- Query agent and query plan (`literate.stages.search`, `literate.core.queryplan`, H2-4b) (taken out, #973)
- Citation export (`literate.export.citations`, H4-4 part 1)
- Approving queries, full runs, results (`ProjectFlow.approve_queries`, `run_searches`, H2-4c) (taken out, #973)
- Deduplication and PRISMA identification (`literate.core.dedupe`, `literate.core.prisma`, H2-5)
- Citation lookups (`CitationSource`, `literate.tools.snowball_tools`, H2-6a) (taken out, #973)
- Snowball step (`literate.stages.snowball`, `literate.core.snowball`, H2-6b) (taken out, #973)
- Screening one paper (`literate.stages.filter`, `literate.core.screening`, H3-1a)
- Screening the library (`run_filter`, H3-1b)
- People's decisions (`literate.core.decisions`, H3-2a)
- Calibration (`literate.core.calibration`, H3-2b)
- Calibration first, human checks at approval (H3-2c)
- The decision record, bulk confirm and the manual path (H3-3)
- Quote check (`literate.core.quotes`, H4-1a)
- Answering one paper (`literate.stages.review`, `literate.core.answers`, H4-1b)
- The review run (`run_review`, H4-1c)
- People's answers and notes (H4-2a)
- Review calibration, the approval gate and the manual path (H4-2b)
- Synthesis document and report (`literate.core.synthesis`, H4-3a)
- The synthesis run (`literate.stages.synthesis`, H4-3b)
- PRISMA counts, the diagram and the exports (`literate.core.prisma`, `literate.export.report`, H4-4b)
- The evaluation harness (`literate.evaluation`, `literate eval`, `make eval`, H4-5a)
- Checkpoint views (`literate.core.views`, H5-1a)
- API run routes (H5-1b)
- API routes for the person (H5-1c)

Companion to `docs/SPEC.md` §3. Each section describes one part as built, with the interfaces later
backlog items rely on. Sections are added as the parts land.

## Project store (`literate.core.store`, H0-2)

`ProjectStore` is the only class that writes inside a project folder (`<root>/<slug>/`, layout in SPEC
§3.1). The root is `./projects` or `$LITERATE_PROJECTS_DIR` (`literate.core.paths.projects_root()`);
callers pass the root explicitly, so tests use a temporary folder.

Guarantees:

- **Atomic writes.** Every file write goes to a temp file in the same directory, is fsynced, then
  `os.replace`d over the target, then the directory is fsynced, so a reader sees the old file or the new
  one, never a partial one. On failure the temp file is removed and the old file is intact. `create`
  builds a new project under a temporary name and renames it into place last, so a failure never leaves
  a half-made folder under the real slug.
- **Versioned documents never change.** `write_version(kind, text)` creates the next `vNNN` file for
  `brief` (`brief/brief.vNNN.md`), `protocol` (`protocol/questions.vNNN.yaml`), `report`
  (`reports/report.vNNN.md`) or `query_plan` (`searches/plan.vNNN.yaml`, H2-4b), and the grounded interview's state
  `scoping_state` (`protocol/interview-state.vNNN.json`, H15). `read_latest`, `read_version` and `list_versions` read them. The file is
  created exclusively (hard link from the temp file; on file systems without hard links such as exFAT
  or some network mounts, an `O_EXCL` create that removes its partial file if the write fails), so a
  duplicate version number is an error, never an overwrite. Every file the store writes gets mode
  `FILE_MODE` (0600, owner-only) whichever path wrote it, the logs included
  (in projects created from TD-1 on; earlier projects keep their logs' old mode, and a missing log is
  refused, never recreated), and a text read that is not valid UTF-8 (a version, a
  note, a report artefact) is a `CorruptProjectError`.
- **Logs are append-only.** `append(log, record)` adds one JSON line to `decisions`, `answers`, `chat`,
  `events` or `costs`, after checking the record is the log's model (`Decision`, `Answer`,
  `ChatMessage`, `Event`, `CostRecord` in `literate.core.models`) and re-validating its values, so a
  record built with `model_construct` cannot poison the log. Models also validate on assignment.
  `read(log)` returns the records in order and names the line number if one cannot be parsed.
  There is no method that truncates or rewrites a log.
- **Names are validated.** Slugs match `[a-z0-9][a-z0-9-]{0,63}`, paper and run ids
  `[A-Za-z0-9][A-Za-z0-9_-]{0,127}`, upload names a single safe path component (Unicode letters and
  digits, `.`, `_`, space, `-`; NFC-normalised; no leading dot, no trailing space or dot). Anything
  else raises `InvalidNameError` before any path is built. `add_file` refuses (`RecordExistsError`) a
  name that differs from an existing upload's only in case, since on a case-insensitive file system
  (the macOS default) they are one file; `literate run --questions` and upload compare names
  case-folded too.
- **Every write re-validates.** `write_paper`, `write_pages`, `write_search_run` and `append` validate
  the record's current values before writing (`model_copy(update=…)` and `model_construct` bypass
  pydantic's checks). Every read wraps a parse or validation failure, or a missing log file, in
  `CorruptProjectError`, so callers catch one family: `StoreError`.
- **Fixed identity.** `update_meta` refuses to change `slug` or `created`; `open` raises
  `CorruptProjectError` if `project.yaml` cannot be parsed or names a different slug than its folder.
- **Platform note.** The directory fsync after a write is skipped on Windows, where a directory cannot
  be opened for fsync; writes stay atomic there, only durability across a power loss is weaker.

Other files: `write_paper`/`read_paper`/`list_papers` (`papers/<id>.json`, `PaperRecord`; `read_papers` gives every paper in one read, one query on Postgres, #548),
`write_pages`/`read_pages` (`text/<id>.pages.json`, a list of `PageText`), `write_search_run`/
`read_search_run` (`searches/<run_id>.json`, `SearchRun`), `write_note`/`read_note` (`notes/<id>.md`),
`add_file`/`read_file`/`list_files` (`files/`), and `write_report_artifact`/`read_report_artifact` for
the regenerated `reports/prisma.json`, `references.bib` and `papers.csv`.

`project.yaml` holds `ProjectMeta`: slug, name, review type, settings bundle, protocol version, creation
time, and the current stage and status that the stage machine (H0-3) persists through `update_meta`.
`Decision`, `Answer`, `CostRecord` and `SearchRun` each carry the `protocol_version` they were made
under (SPEC §2 rule 3).

A test (`tests/core/test_store.py::test_only_store_writes_files`) scans `src/` and fails if any other
module opens a file for writing or imports a vendor SDK outside `literate.runtime`.

Assumption: one local process owns a project folder at a time, so there is no cross-process locking in
v0 (recorded in `docs/DECISIONS.md`).

## Stage machine (`literate.core.machine`, H0-3)

`StageMachine(store)` moves a project through its checkpoints (`literate.core.stages.CHECKPOINTS`):
`project`, `scoping`, `gather.upload`, `gather.search`, `gather.snowball`, `filter`, `review`,
`synthesis`, `done`. The three `gather.*` checkpoints are the sub-steps of the `gather` stage, each with
its own approval; `stage_of("gather.search")` is `"gather"`. `ProjectMeta.current_stage` holds the
checkpoint name and `stage_status` its status.

Transitions, all on the current checkpoint only:

| method | from | to |
|---|---|---|
| `start_drafting(stage)` | `not_started`, `sent_back`, `failed` | `drafting` |
| `submit(stage, summary)` | `drafting` | `awaiting_review` |
| `approve(stage, by)` | `awaiting_review` | `approved`, then the next checkpoint at `not_started` |
| `send_back(stage, note, by)` | `awaiting_review` | `sent_back` |
| `fail(stage, reason)` | `drafting`, `awaiting_review` | `failed` |
| `reopen(stage, note, by, data)` | `awaiting_review` | `drafting` (H2-4c) |

`reopen` is a person's act (human id; `auto` only under the eval flag) for a checkpoint reviewed in
parts: it accepts one part and returns the checkpoint to drafting for the next, never advancing it.
Its note is not a send-back note, so it never reaches the agent's context; `data` is stored in the
same `stage.reopen` event.

Anything else raises `TransitionError` and changes nothing. Approving `synthesis` moves to `done`
(status `approved`), where no action is accepted.

**The approval rule (SPEC §2 rule 1) is code, not prompt.** `approve` is the only transition that
advances, and it requires a human id: `""`, `"agent"` and `"system"` raise `ApprovalError`; `"auto"` is
accepted only when `LITERATE_AUTO_APPROVE=1` (the eval) and the event then records `by: "auto"`.
`send_back` is a checkpoint decision too and takes the same human ids (never `auto`).
Agents never get an approve tool; the CLI (H0-8) and the chat (H1-3) call these methods and there is no
other path. A property-style test runs random action sequences and checks that the checkpoint index
always equals the number of approve events.

**Persistence and resume.** Every transition appends an `Event` with `kind="stage.<action>"`, the
stage, the actor and `data` (`from_status`, `to_status`, `current_stage`, `current_status`, plus
`summary`, `note` or `reason`) to `events.jsonl` first, then updates `project.yaml`. The events log
is the source of truth: a transition appends the event, adopts the new state in memory, then
refreshes `project.yaml`; on construction the machine replays `stage.*` events (validating
checkpoint and status, raising `CorruptProjectError` otherwise) and repairs `project.yaml` if a
crash left it behind, so a restarted process resumes at the same checkpoint and status (the
prototype restarted at step 0). `send_back_notes(stage)` returns the notes of every send-back of a
stage, oldest first, for the agent's context on the next draft; `failure_reason()` returns the
current checkpoint's latest `fail` reason while it is `failed` (in `status --json` and the API's
project status). A test scans `src/` so that only
`machine.py` sets the stage fields.

## Runtime contract, fake runtime and cost tracker (`literate.runtime`, H0-4)

`literate.runtime.base` is the contract between stage code and any backend. A stage builds an
`AgentTask` (system prompt, `Message` list, `ToolSpec` list as JSON schema, optional `output_schema`,
model hint, `max_turns`, `max_output_tokens`, `budget_remaining_usd`, stage, protocol version, seed)
and calls `runtime.run(task, tools)`, where `tools` is a `ToolExecutor` (the registry of H0-6: one
`call(ToolCall) -> ToolResult` method). The runtime owns the tool-use loop and returns an
`AgentResult`: `output` (validated against the schema), `trace` of tool calls and results, `usage`,
`cost_usd`, `model`, `runtime`, `turns` and a `stop_reason`: `completed`, `max_turns`, `budget`, `error`
or `invalid_output`. Only `completed` is success (`result.ok`); every failure is a result with a reason,
never an exception and never a fake success. Tasks and results are plain pydantic records so an adapter
in another process (H5-5) can receive them. `prompt_hash(task)` is a sha256 of what the model saw
(system, messages, tools, schema; not the limits); `validate_output` uses `jsonschema`.

`literate.runtime.cost.CostTracker(store, budget_usd, prices)` records every LLM call to `costs.jsonl`
through the store (`record(...)` → `CostRecord` with runtime, model, tokens, USD, stage, prompt hash,
protocol version, and `requested_model`: the model name the call asked for, where `model` is the model
the provider says answered; set by the OpenAI and Anthropic adapters when the response names a model,
`None` otherwise and in records from before H13-12) and refuses a call before it is made when `spent + estimate > budget` (`check(model,
tokens_in, max_tokens_out)` raises `BudgetExceededError`). It starts from the USD already in the log, so
a restart keeps counting. The budget is the review's own `budget_usd` from `config.yaml`, capped
by `LITERATE_BUDGET_USD` (default 25), which is also the budget of a review that sets none
(`review_budget`); NaN, infinity and negatives are rejected. A task's own `budget_remaining_usd` is a
second, per-task cap that the runtime
enforces on top: it stops with `budget` once the task's spending plus the next estimate would exceed it.
The estimate covers everything the model would see on that turn, tool results included. Prices are a table of
USD per million tokens keyed by model name, replaceable through `prices`; a dated snapshot name the
API reports (`gpt-4o-mini-2024-07-18`) resolves to its base entry (`gpt-4o-mini`), so the pre-call
estimate and the post-call record use the same rate. Nothing else is inferred: `gpt-5-pro` and `o3-pro`
are listed at their own (much higher) rates, and any other unlisted variant or unknown model is charged
at a conservative fallback rate and its record carries `price_source: "fallback"`.

**Budget warnings and the cost estimate (H13-5).** When a recorded call takes spending to 80% and
then 95% of the budget, the tracker appends a `budget.warning` event (`threshold`, `budget_usd`,
`spent_usd`, `message`) to the project's events, so the run's live event stream carries it. Each
threshold warns once per budget value (read back from the events, so another process or a later run
does not repeat it); a raised budget may warn again at its own thresholds. The refusal past the
budget is unchanged.

`literate.core.cost_estimate.estimate_run` is the "cost agent": deterministic arithmetic, not an
LLM. For a run it counts the items still to do, takes the tokens of its own past runs (the
`agent.run` events of its agent at its checkpoint) divided by the items those runs did, so a retry
or a repair run counts toward its paper (`source: "history"`), else the defaults below (`source:
"defaults"`), and prices them for the review's model and every other model in the price table:
`low` is 0.75 times, `high` 1.5 times the per-item tokens times the items. `fits` is `yes` when the
review's model's high end fits in what is left of the budget, `maybe` when only the low end does,
`no` otherwise; the `local` runtime is free. `GET /projects/{slug}/cost-estimate?run=<run>` answers
it (any member may read it). The runs and their defaults (tokens per item, in / out):

| run | checkpoint | items | in | out |
|---|---|---|---|---|
| `scoping` | scoping | 1 | 12,000 | 3,000 |
| `scoping.explore` | scoping | 1 | 20,000 | 4,000 |
| `scoping.criteria_trial` | scoping | papers, at most 10 | 3,000 | 500 |
| `gather.search` | gather.search | 1 | 15,000 | 3,000 |
| `gather.snowball` | gather.snowball | 1 | 20,000 | 3,000 |
| `screening.guide_draft` | filter | 1 | 10,000 | 3,000 |
| `filter` | filter | papers without the agent's decision | 3,000 | 500 |
| `screening.rescreen` | filter | decisions under an older guide | 3,000 | 500 |
| `screening.round` | filter | papers, at most 40 (the pool) | 3,000 | 500 |
| `screening.model_check` | filter | the person's decided papers, at most the size asked (`&size=`, 20 by default); 0 below 10 | 3,000 | 500 |
| `filter.fulltext` | filter.fulltext | candidates without a final decision | 15,000 | 800 |
| `review` | review | papers to review without answers | twice the characters of text the review sends of a paper (at most 60,000), averaged over the papers to do; 100,000 when none has text | 3,000 |
| `appraisal` | appraisal | included studies | 15,000 | 2,000 |
| `synthesis_plan` | synthesis | 1 | 15,000 | 3,000 |
| `certainty` | synthesis | 1 | 15,000 | 3,000 |
| `synthesis` | synthesis | 1 | 30,000 | 6,000 |

The review default is sized from the papers (#666). In two live benchmark runs a review's input
tokens were 7.1 and 9.5 times the tokens of the text it sends of a paper (taken as a quarter token
per character): about 98,000 and 131,000 per paper against the earlier flat 15,000. The factor 2.0
per character is that measured ratio; it covers the paper sent again with each model call of the
first run (two to six), the prompt and questions, tool results and the repair run's pages. `_review_tokens` reads the text of at most 50 of the
papers still to review; `source` stays `"defaults"`. `filter.fulltext` and `appraisal` also read
whole papers and keep their flat defaults until a live run measures them.

`agent.run` records the checkpoint and the agent (`by`), not the kind of job, so history is read
per agent: the guide agent's runs at `filter` never price screening, nor the criteria trial's
(`filter-agent` at `scoping`) the scoping draft, nor a model check's (`model-check-agent` at
`filter`, H13-6b) the screening. The scoping draft, its interview turns and the
exploration are all `scoping-agent` at `scoping` and cannot be told apart, so `scoping` and
`scoping.explore` always use their defaults. Items done are the agent's decisions (plus learning
round pools) for screening, criteria-trial rows, full-text decisions, papers with the review
agent's answers, studies with the appraisal agent's judgements, the papers the checks screened for a model check
(its history is `model-check-agent`'s, read from its `model.checked` events), and one per run
otherwise. A run that takes a size (`screening.model_check`) is priced for the size given as
`&size=` (10 to 50; 422 for any other run). With the
`local` runtime the configured row is zero (named `local` when no model is set) and `fits` is `yes`.

`literate.runtime.fake.FakeRuntime(script, tracker)` plays `FakeTurn`s through the same loop: a turn is
tool calls (executed through the executor, results fed back as `tool` messages; an executor exception
becomes an error result), a final output (schema-checked), or an error. Every turn is charged through
the tracker, so stage tests cover the happy path, tool errors, invalid output, API errors, turn limits
and budget exhaustion without a network. A script can also be a callable from the messages so far to the
next turn.

## The `openai` runtime (`literate.runtime.openai_adapter`, H0-5)

`OpenAIRuntime(tracker, client=None, model=None, max_retries=3, backoff_seconds=1.0, sleep=time.sleep)`
is the default backend (`LITERATE_RUNTIME=openai`; `literate.runtime.select.make_runtime` builds a
runtime by name). It talks to the Chat Completions API with function tools, the same API the prototype's
`agents/services/llm_service.py` used, and runs the loop described above for the fake runtime:

- Each `ToolSpec` becomes a function tool. When the task has an output schema, a synthetic
  `submit_output` tool whose parameters are that schema is added; the model ends the run by calling
  it, and the arguments are validated with `jsonschema`. A valid submission is `completed`; an
  invalid one is answered with a `submit_output` tool result `rejected: <reason>. Fix this and call
  submit_output again.`, recorded in the trace, and the model may resubmit up to
  `runtime.base.MAX_CORRECTIONS` (2) times; the next failure is `invalid_output` with the last
  reason and output. A run that reaches `max_turns` with its last submission rejected and never
  corrected is also `invalid_output`, with that reason and `(not corrected within N turns)`; a
  budget stop stays `budget`. The `anthropic` and `fake` runtimes do the same (the fake only when
  its script has a later turn). Without a schema the assistant's text is the output. A text answer
  where a schema was required gets one nudge to call `submit_output`, then counts as
  `invalid_output`; a valid JSON text answer is accepted as is. Before the last allowed turn (when there
  is more than one and a schema) the request carries one more user message, `LAST_TURN` ("This is
  your last turn: call submit_output now…"); `anthropic` adds it to the tool-results turn so roles
  keep alternating (H6-7). The `claude_agent_sdk` and `codex` runtimes keep their own turn loops and
  get no such notice. A task's `output_rules` (a second
  JSON schema, H6-1b) are checked after the schema by every runtime (`submission_problem`) but never
  sent to the API, so they may use `if`/`then`; a breach gets the same correction turn. A breach
  message names the value (at most 80 characters of it) or, for a length rule, the count.
- Tool calls are parsed (`ToolCall`), executed through the `ToolExecutor` (an exception or unparsable
  arguments become an error `ToolResult`), appended to the trace, and sent back as `tool` messages.
- Before every call the budget is checked (tracker, then the task's own cap) from an estimate of the
  whole conversation so far. After every call the response's real `prompt_tokens` and
  `completion_tokens` are recorded through the tracker with the model name the API reported, the stage,
  the prompt hash and the protocol version.
- Retries: `RateLimitError`, `APIConnectionError`, `APITimeoutError` and any 5xx `APIStatusError` are
  retried up to `max_retries` times with exponential backoff (`backoff_seconds * 2**attempt`); 4xx errors
  are not. The SDK's own retries are disabled so this is the only retry policy. Exhausting the retries
  or hitting a 4xx returns `stop_reason="error"` with the exception's name and message.
- `finish_reason="length"` (cut off) and `content_filter` (blocked) are errors; an empty text answer
  where text was the expected output is `invalid_output`. Never a partial or fake success.

The model is the task's hint, else `LITERATE_OPENAI_MODEL`, else `gpt-4o-mini`; `seed` and
`max_completion_tokens` are passed through. Tests never call the API: an in-memory client returns
responses built from recorded JSON under `tests/runtime/fixtures/openai/` or raises SDK exceptions, and
a test patches `socket.connect` to prove no network is touched.

## The `anthropic` runtime (`literate.runtime.anthropic_adapter`, H5-4)

`AnthropicRuntime(tracker, client=None, model=None, max_retries=3, backoff_seconds=1.0, sleep=time.sleep)`
talks to the Messages API with client-side tools, the same call the prototype's
`agents/services/llm_service.py` (`AnthropicClient`) made, and runs the loop above. Select it with
`LITERATE_RUNTIME=anthropic` or `make_runtime("anthropic", tracker)`. There is no `ANTHROPIC_API_KEY`
in this environment, so nothing here calls the live API; the live comparison waits on a key.

The wire format differs from OpenAI, the stop reasons do not:

- Each `ToolSpec` becomes a tool with `input_schema`. `submit_output` is added when the task has an
  output schema, and a text answer where a schema was required gets the same one nudge. Tool results
  go back as `tool_result` blocks on a single `user` message (the API has no `tool` role). `system`
  is a parameter, not a message. `AgentTask.seed` is not sent: the Messages API has none.
- `stop_reason="max_tokens"` (cut off), `refusal` (blocked), `model_context_window_exceeded`, an
  unexpected reason such as `pause_turn`, an empty message, a missing `usage` object, and a content
  block this adapter did not request (server tools) are errors. `thinking` blocks are echoed
  unchanged so a later turn stays valid; this adapter does not turn thinking on.
- Token counts are the response's `input_tokens` and `output_tokens`. Cache-read tokens are counted
  as input and cache-write tokens are counted double (the 1-hour write rate), so a reported cache is
  never free and never under-charged. The adapter does not request prompt caching.
- Retries match the openai adapter: rate limit, connection, timeout and 5xx, with the SDK's own
  retries disabled. A dated snapshot id (`claude-haiku-4-5-20251001`) is priced as its alias.

The model is the task's hint, else `LITERATE_ANTHROPIC_MODEL`, else `claude-haiku-4-5`. Tests use
hand-written JSON under `tests/runtime/fixtures/anthropic/` that follows the SDK's `Message` schema
(nothing was captured from the live API; there is no key) and the same socket patch as the openai
tests. Replace those files with real responses once a key exists.

## Tool registry and allowlists (`literate.tools`, H0-6a)

`literate.tools.registry.Tool(name, description, parameters, fn)` is one stage tool: the name and
JSON schema the model sees (its `spec` is the runtime contract's `ToolSpec`) and the function
`fn(context, arguments)` that runs. Names are lower snake case; `approve`, `send_back` and
`submit_output` are reserved (design rule 1: an agent can never be handed an approve tool; the
runtime's synthetic output tool cannot collide with a real one). The schema is checked when the tool is
built, and must describe an object; a `Tool` that breaks these rules fails at construction with a
pydantic `ValidationError`. `ToolRegistry` holds every tool by name (`register`, `add`, the
`@registry.tool(...)` decorator, `get`, `spec`, `names`); a duplicate name is a `RegistryError`, and
`add`/`tool` report a reserved name or a bad schema as `RegistryError` as well, so a loader can catch
one exception type. The default schema is an object that accepts no arguments.

`literate.tools.allowlists.ALLOWLISTS` maps every checkpoint except `done` to the frozenset of tool
names its agent may call (design rule 4), following the table in SPEC §3.8: the read tools
(`read_brief`, `read_protocol`, `list_papers`, `read_paper_pages`, `search_paper_text`) plus
`write_draft` at the drafting checkpoints, `search_database` only at `gather.search`,
`fetch_references`/`fetch_citations` only at `gather.snowball`, `record_decision` only at `filter`,
`record_answer` only at `review`; `project` has none. Lists are keyed by checkpoint, not stage, because
the gather sub-steps differ. A name may be on a list before its tool exists.

`StageTools(registry, ToolContext(store, checkpoint, protocol_version, by))` is the `ToolExecutor` a
stage hands to the runtime. `specs()` returns the specs of the allowed tools that are registered, sorted
by name, for `AgentTask.tools`. `call(ToolCall)` refuses a tool that is not on the checkpoint's list
(even if registered), reports an allowed-but-unregistered tool as not implemented, validates the
arguments against the schema with `jsonschema`, runs the function with the context, and requires a
JSON-serialisable output. A `ToolError` raised by the tool passes its message through; any other
exception becomes `"<tool> failed with <Type>: <message>"`. Every outcome is an error `ToolResult`,
never an exception into the runtime. Every call, successful or not, appends one `Event` of kind
`tool.call` to `events.jsonl` through the store, with the tool name, call id, argument *keys*, `ok`, the
error, the output size and the duration; argument values and outputs are not copied into the log,
and validation messages, which quote the offending value, are cut at 300 characters. The audit write
is the one thing in `call()` that can raise (a store error): a call that cannot be audited must not
look like success, and both runtimes turn that exception into an error result.

## The read tools (`literate.tools.read_tools`, `literate.tools.textsearch`, H0-6b)

Five tools give every drafting checkpoint its read-only view of the project; `register_read_tools`
puts them on a registry and `literate.tools.default_registry()` returns a registry with every tool
implemented so far. Each is a plain function over `context.store`; a store error becomes a `ToolError`
with the reason, never empty fake content. Every schema refuses unknown properties.

- `read_brief()` → the latest brief `{version, text}`; an error when there is no brief yet.
- `read_protocol(version?)` → the latest protocol, or one version; an error if missing.
- `list_papers(limit?, offset?)` → `{count, offset, papers: [...]}` with id, title, authors, year,
  doi, `found_via`, `page_count` and `has_text` per paper, sorted by id; no abstracts; `limit`
  defaults to 100 and may not exceed 500.
- `read_paper_pages(paper_id, pages?, max_chars?)` → `{paper_id, page_count, pages: [{page, text}],
  truncated}`; the requested pages (default all) in order, capped at `max_chars` (default 40 000) by
  cutting the last page and setting `truncated`; `max_chars` may not exceed 200 000; unknown paper,
  not-yet-ingested paper and pages out of range are errors.
- `search_paper_text(query, paper_ids?, limit?)` → `{query, papers_searched, hits: [{paper_id, page,
  score, snippet}], note?}`: BM25 (`literate.tools.textsearch`, k1 = 1.5, b = 0.75, pages as
  documents, NFKC-normalised lowercase Unicode word tokens minus one-character tokens and a short
  stopword list, so PDF ligatures such as `ﬁ` match `fi`)
  over every paper with extracted text or over `paper_ids`; up to `limit` hits (default 10, max 50)
  ordered by score, then paper id, then page, so results are deterministic; a snippet of about 240
  characters around the page's most informative matching term (highest idf), matched as a whole
  token. An empty or stopword-only query, or no match, returns no
  hits and a `note`. Unknown `paper_ids` are an error; papers without text are skipped. No embeddings
  and no new dependency in v0.
## Settings bundles (`literate.core.review_types`, H0-7)

`ReviewSettings` is the typed bundle of SPEC §3.3: `name`, `reviewers` (1 or 2),
`agent_may_exclude_alone`, `human_checks` (`all`, `unsure_and_includes` or `spot_check:<fraction>`,
kept as the spec's string and parsed on demand into `HumanChecks`, whose `applies_to(decision)` says
whether a human must check a decision by rule), `quality_scoring`, `required_fields`,
`reporting_checklist` (`PRISMA-ScR`, `PRISMA-2020+PRISMA-S` or `PRISMA-RR-draft`) and
`calibration_size` (default 20). Bundles are frozen, strict pydantic models with unknown fields
forbidden; `required_fields` is a tuple, so a stage cannot change the shared bundle in place either.
`applies_to` refuses an unknown decision value rather than answering "no check needed".
`BUNDLES` is a read-only mapping of the three built-ins (`scoping`, `systematic`, `rapid`), reached
through `get_bundle(name)` (`UnknownBundleError` otherwise) and listed by `bundle_names()`.

The store is wired to it: `ProjectStore.create` calls `validate_bundle(review_type, settings_bundle)`
before creating anything, so an unknown type or bundle never produces a folder, and `store.settings`
returns the bundle named in `project.yaml` (raising `UnknownBundleError` if that name is unknown to
this build; opening the folder itself still works, because the store is not the validator). Stages read
`store.settings` rather than hard-coding behaviour; the dual-reviewer and quality-scoring features
that `systematic` and `rapid` switch on are later backlog items.

## Command line (`literate.cli`, H0-8)

`literate` is an argparse program with one function per sub-command, each `(args, Output) -> exit
code`. Commands open the project through `ProjectStore` and drive `StageMachine`; the CLI writes no
file itself and imports no vendor SDK. `new <slug> --name --type [--bundle]` creates the folder and
runs the `project` checkpoint to `awaiting_review` (`start_drafting` and `submit` by `literate-cli`),
so the user's first action is `approve <slug> project --by <id>`. `status` prints checkpoint, status,
counts of papers, decisions and answers, USD spent (summed from `costs.jsonl`; the raw sum in JSON,
four decimals in text) and the current checkpoint's send-back notes (the list in JSON, the count in
text), and `model_changes` (H13-12): each time a provider moved a requested model name to another
model during the review (`literate.core.model_changes.model_changes` reads them from `costs.jsonl`:
on one runtime, a call whose `requested_model` equals an earlier call's and whose `model` differs
from that name's previous call; choosing another name is not a change, and records without
`requested_model` are left out). JSON and `GET /projects/{slug}` list every change with its runtime,
name, `before`, `after`, time, stage, `calls_before` and a `message`; the text, and the warning on
every stage page of the web UI, show the latest three and count the rest; `methods.md` lists them all
under "Models, runtime and cost", each date and call count linked to `costs.jsonl`. It is a warning
only and blocks nothing. `show project` nests the bundle under `settings`, so the project's `name` and the bundle's
do not collide. Text mode prints booleans as `true`/`false` and sequences comma-separated. `approve` and `send-back` pass straight to the machine with `--by`
(default `$USER`; refused if empty), so the human-only rule stays in the machine and the CLI only
reports its errors. `show` prints the settings bundle for `project`, the latest protocol for
`scoping`, and the latest brief with a note for every other checkpoint. `chat`, `export` and `eval`
exist in the help and exit 3 with the backlog item that delivers them.

`run <slug> scoping [--questions FILE]... [--request TEXT] [--runtime NAME] [--model M]` (H1-2c)
reads, name-checks and parses every question list first (two lists with one name, or a name already
taken in `files/` by different content, are refused; identical content is reused), builds the runtime (`--runtime`, else
`$LITERATE_RUNTIME`, else `openai`; the budget from `$LITERATE_BUDGET_USD`), and only then copies the
lists into `files/` and calls `run_scoping`. A missing API key is `RuntimeConfigError`
(`runtime.base`, exit 2); any other exception from building a runtime is a bug and propagates. It prints the status, protocol version, stop reason and
cost; a run whose checkpoint failed prints the same facts plus the reason and exits 1. `run <slug>
gather.search` and `run <slug> gather.snowball` are refused with the reason (exit 2; the steps
were taken out in #973, and `approve-queries` with them); `show <slug> gather.search` prints an old
project's latest plan, who approved its queries, and its full runs. `run` for a later checkpoint
exits 3 naming its backlog item. `edit <slug> scoping FILE [--by]` replaces the
draft with the person's edited protocol through `ProjectFlow.edit_protocol`: only at `scoping`
while no agent is drafting, only by a human id, only if the file parses as a `Protocol`; it is stored
as the next version (canonical YAML) with a `protocol.edited` event, and approval then adopts it.
Before any draft (`not_started`), or after `sent_back` or `failed`, the person writes the protocol
without the agent (H1-12a): drafting starts and the version is submitted in their name, and the
event says `written: true`.

Output is `key: value` lines, or one JSON object with `--json` (the same facts). Errors from the
store, the names module, the bundles, the protocol and the machine are printed as `literate: <message>`
on stderr with exit 2; `--version` prints the version and no command prints the help with exit 2.

## Brief, project flow and task builder (`literate.core.brief`, `literate.core.flow`, `literate.stages.base`, H1-1)

The brief (SPEC §2 rule 6) is Markdown with four fixed sections: `Project`, `Review question`,
`Decisions so far` and `Stage log`. `initial_brief(meta, settings)` renders the first version from the
project record and its settings bundle; `section`, `replace_section` and `append_stage_section`
transform the text without touching other sections (a later stage replaces `Review question`; every
approval adds one dated line to `Stage log`); a body with a `## ` heading line is refused, since it would add a section). Writing is the store's job (`brief/brief.vNNN.md`).

`ProjectFlow` is what the CLI and the API drive. `ProjectFlow.create(...)` creates the store, writes
brief v1 and submits the `project` checkpoint as `literate-flow`; `start_drafting`, `submit`,
`send_back` and `fail` delegate to the `StageMachine` unchanged, so the human-only rule is still
decided in one place. `approve(checkpoint, by, summary)` lets the machine decide, then writes the
next brief version with the stage-log line and appends a `brief.updated` event; if the machine
refuses, nothing is written; if the brief write fails, the approval stands and a `brief.failed`
event records the error. If the project has no brief, the flow writes one from `initial_brief` and
sets `recreated: true` in the `brief.updated` event. The flow never approves on its own.

`literate.stages.base.build_task(store, checkpoint, system, tracker, ...)` is how every stage agent
starts a call: it returns the `AgentTask` and the `StageTools` executor to run it with. The system
prompt is the stage's text, then the latest brief under `# Project brief (vN)`, then the checkpoint's
send-back notes under `# Notes from the reviewer`; the tools are the checkpoint's allowlist as the
registry implements it; `budget_remaining_usd` is what the cost tracker has left; `stage` and
`protocol_version` come from the project. With no brief it raises `BriefMissingError` rather than
calling a model without the shared memory.

## Protocol document (`literate.core.protocol`, H1-2a)

A protocol version (`protocol/questions.vNNN.yaml`) is a `Protocol`: the `review_question`, the
`research_questions` (`RQ1…`, H1-9b; none in a protocol from before them), the `questions` (`Q1…`, at
least one `extract`; `extract_questions` and `gap_questions` select them; review uses only the
extract questions, synthesis answers the gap questions and each research question;
each with an `answer_type` of `text`, `yes_no`, `number` or `category`, the categories for a
category question, a `kind` of `extract` (answered per paper) or `gap` (answered across papers in
synthesis, always `text`), `serves` (the research questions it helps answer; may be empty), a
`source` of `agent` or `user`, and `duplicate_of` when a merge found a twin), the `inclusion` (`I1…`) and `exclusion` (`E1…`) criteria, the agent's
`recommendation` (review type and reason) and its `clarifying_questions`. Models are frozen;
`protocol_to_yaml` and `protocol_from_yaml` convert to and from the file, and every read error is a
`ProtocolError` with a short reason.

The scoping agent submits `SCOPING_OUTPUT_SCHEMA` (texts only; every array and string bounded, no
blank text; a drafted question is a category question with two or more distinct categories, another
type with none, or a `text` gap question, and names its `kind` and at least one research question it
`serves` by position, `RQ1` first; at least one research question is required);
`protocol_from_output` validates it and assigns the ids. `parse_question_list(data, filename)` reads
a user's list (YAML, or plain text one per line) as `source: user` questions, and
`merge_questions(user, agent)` puts the user's questions first and the agent's after them, flagging
rather than dropping an agent question that repeats a user one (`is_duplicate`: same normalised
text, or similarity ≥ 0.85).

## Scoping agent (`literate.stages.scoping`, H1-2b)

`run_scoping(flow, runtime, tracker, question_files=..., request=...)` is one agent run at the
`scoping` checkpoint. It reads the named question lists first (a bad list raises `ProtocolError`
before any transition or model call), starts drafting (or resumes a checkpoint left `drafting`),
builds the task with `build_task` (brief, send-back notes, the `scoping` tools) and a first message
holding the person's request, their questions, the text uploads (up to 20,000 characters) and the
names of other uploads, and runs it with `SCOPING_OUTPUT_SCHEMA` as the output schema and
`scoping_output_rules()` as its rules: no inclusion or exclusion criterion may hold a `PLACEHOLDER`
(`to be defined`, `TBD`, `a specific year`, `YYYY`, `[year]`, `<language>` …), so a drafted blank
gets a correction turn, and the prompt says to leave such a criterion out and ask for the value in
`clarifying_questions` (H6-5). A person's own edits are not checked. Every run appends an
`agent.run` event. A completed run's output becomes a `Protocol` (the user's questions
merged in first), is written as the next protocol version, its clarifying questions are appended to
`chat.jsonl` as `agent` messages, and the checkpoint is submitted with a summary. A runtime error,
max turns, budget, schema-invalid output, an output the protocol model refuses, or an exception
from the runtime fails the checkpoint with the reason; nothing is written or submitted in its place.

Approving `scoping` through `ProjectFlow.approve` adopts the latest protocol version: it is read and
validated before the machine approves (no protocol, or an unreadable one, is a `TransitionError`
and nothing is written), then `project.yaml` gets the `protocol_version`, a `protocol.adopted` event
is recorded, and the brief's `Review question` section shows the question, the questions, the
criteria and the recommendation, one line each. If recording the adoption fails, the approval
stands, a `protocol.failed` event records the error and the brief does not claim the protocol. If
only the `protocol.adopted` event cannot be appended, `project.yaml` already holds the adoption, so
the brief shows it and the missing event is logged to stderr. `agent.run` carries `usage_known:
false` when the runtime raised: its turns and tokens are lost, while its cost comes from the cost log.

## Project chat (`literate.stages.chat`, H1-3)

`chat_turn(flow, runtime, tracker, text, paper=None)` appends the person's message to `chat.jsonl`, runs the chat
agent once and appends its reply. The agent's context is `chat`, not a checkpoint: its allowlist
(`CONTEXT_ALLOWLISTS["chat"]`) is the read tools only, and its events have `stage: chat`. Its system
prompt holds the brief and where the project is (checkpoint and status); its messages are the last
20 chat messages (agent replies as assistant turns, `system` messages marked) and the new one.
`paper` (also in the body of `POST /projects/{slug}/chat`) is the paper on the person's screen in the
Review workspace: the prompt then names its id and title, never its answers, and an id that is not in
the library is refused (404) before anything is written (H5-12). A calibration paper nobody has
answered yet (`core.answers.blind_papers`, only while the review is at `review`) is refused too (422),
and the chat's tools withhold its text (`ToolContext.withheld`), so the chat's reading cannot shape a
blind answer (rule 5); the review view lists these papers as `chat_withheld` for the page (H5-12b). Its
output (`chat_output_schema(checkpoint, status)`) is a `reply` and at most one `action`, built for
the project's state so that only a command the CLI would accept can be proposed: `run` (with a
request) for the current checkpoint when it has an agent and is not awaiting review or approved,
`send_back` (with a note) when it awaits review; approve is never in the schema. The system prompt
lists the actions possible now. The task is built before anything is written, so a project with no
brief gets `BriefMissingError` (exit 2 in the CLI) and no orphan message. A proposed
action is recorded as a `chat.action_proposed` event and returned with the shell-quoted `literate`
command that does it; the chat never transitions a stage, so the person stays the one who acts. A
failed run appends a `system` chat message with the reason. `literate chat <slug> "text"` prints the
reply and any proposed command (exit 1 when the turn failed); `literate chat <slug>` prints the
recent chat.

Both agents start through `stages.base.run_agent`, which turns an exception from the runtime into an
`error` result carrying the spend recorded during the run, and `stages.base.record_agent_run`, which
writes the `agent.run` event.

## Ingestion (`literate.ingest`, H2-1a)

`extract_pages(data)` opens a PDF with pdfplumber (ported from the prototype's
`documents/services/ingestion_service.py`) and returns an `Extraction`: one `PageText` per page,
numbered from 1, pages without text included, plus a warning per page whose extraction raised (its
text is empty). An empty file, a file without a `%PDF-` header, a corrupt or encrypted PDF raise
`PdfReadError`; a PDF with no text anywhere raises `NoTextError`. A page's text is built from its
words (`page_text`): words split at a 1.5 pt gap (`X_TOLERANCE`; pdfplumber's default of 3 pt ran
words set apart by kerning together, as in `Ofthe39plausible`), grouped into lines by `top`, words
joined by a space and lines by a newline. `find_gutter` looks for a nearly empty vertical strip
between 40% and 60% of the page width: when at most 0.4 of the lines cross it and each side holds a
quarter of the words, the page is two-column, and each run of lines that do not cross it is emitted
left column first, then right, with lines that cross it (a title, a wide caption) kept where they
stand. Pages with fewer than 40 words are read as one column. Measured on the benchmark papers,
two-column pages score 0.23 or less and single-column pages 0.62 or more (H6-3). Otherwise the text
is kept as extracted; normalising ligatures and hyphenation is the quote check's job (SPEC §3.8).
Rotated characters (pdfplumber's `upright` false, such as arXiv's side stamp) are kept out of the
body and read by `rotated_lines`, one line per vertical run: bottom-up, lines left to right, when
turned counter-clockwise; top-down, lines right to left, when turned clockwise; a gap of more than
1.5 pt along the run starts a word. Runs wholly outside the body's x-extent (the margin) go first
on the page, others (a turned figure label, a sideways table) after the body (H6-4); read with the
body, the stamp came out backwards (`1v74770.2052:viXra`). Projects ingested before H6-3 keep
their old page maps.

`extract_metadata(pages, layout_title)` reads the first two pages. The title is the layout's when
there is one (H13-11b, `pdf.layout_title`, carried in `Extraction.title`: the consecutive lines in
the top half of the first page set in the page's largest type, when that type is at least 15%
larger than the body's; lines are grouped by baseline so small caps stay one line, and a drop cap,
a running head or a list of names is not taken) and it can be a title; otherwise the text is
searched: the title (the first line of at least three
words before the abstract heading that is not a venue, licence, arXiv, e-mail or author-list line,
joined with a wrapped second line; none if the abstract comes first), the
abstract (after an `Abstract` heading up to `Introduction`/`Keywords`/`Index terms`, de-hyphenated,
at most 3,000 characters), a DOI, an arXiv id and a year. The year is the paper's own: from the
arXiv id, else from a publication marker on page 1 (`©`/`Copyright` and a year, a venue in
`VENUES` and a year such as `ICLR 2025` but not inside a citation (after `et al.`, or after a
comma or semicolon inside parentheses, even ones opened on the line before), or a line starting
`Proceedings of`/`Published at`/`Accepted to` … a year), else unknown; a bare year in running text is never used, since on a first page it is
usually a citation (H6-4). It returns `None` for anything it does not find.

`ingest_file(store, name)` reads `files/<name>`, names the paper `p-<first 12 hex of SHA-256>`, and
either records `ingest.duplicate` (the same bytes are already a paper) or writes
`text/<id>.pages.json` and `papers/<id>.json` (`source` and `found_via` `upload`, `file`,
`text_path`, `page_count`; the title falls back to the file name) and records `ingest.done` with
pages, characters, whether a title was found, the page warnings and `text_problems`. That list
(H13-11, `ingest/quality.py::text_problems`, also kept on the paper record and sent with the paper
list) says in sentences what is wrong with the text read: pages that failed, more than 30% of pages
(and at least two) without text, more than 5% of words with glyphs the PDF does not map to characters, more than 5% of
words run together, or half the pages with text under 200 characters; it is empty when the text reads as text. The
library shows such a paper as "Read poorly" and the viewer says why; nothing is refused. A page that
is a picture of text (a scan) is read by OCR (H13-11c, `ingest/ocr.py`): `ingest_file` passes
`ocr.reader()` to `extract_pages`, which sends a page to it when the page has under 200 characters
of its own and one image covers at least half of it (`wants_ocr`), and keeps the OCR text when it
is longer. The reader draws the page at 300 dpi (pdfplumber, pypdfium2) and runs the `tesseract`
program on it, image on stdin and text on stdout, with the languages of `LITERATE_OCR_LANGS`
(default `eng`), at most 120 s a page and 200 pages a PDF. The pages read this way are
`Extraction.ocr_pages`, kept on the paper (`ocr_pages`), in `ingest.done` and sent with the paper
list; the library shows "Read by OCR" and the viewer names the pages. A page OCR fails on, and
pages past the limit, are `ocr: …` warnings in the event; such a page keeps its own text and is
counted by `text_problems` as before. Without `tesseract` on the machine `reader()` is `None` and
no page is read by OCR; the "no text on any page" failure says why (text recognition is not
installed, found nothing, or was not tried because the pages are not scans). A page larger than
40 million pixels at 300 dpi is drawn at a lower resolution (`page_dpi`). Attachments are read without OCR. Any failure, during
extraction or while writing, records `ingest.failed` with the reason (and `pages_written` when a
page map was left without its paper; ingesting the same bytes again rewrites it), writes no paper
record and raises `IngestError`. Encrypted PDFs are recognised by pdfminer's exception classes along
the cause chain, not only by the message.

## Uploads and background jobs (`literate.core.jobs`, `literate.ingest.upload`, H2-1b)

`JobRunner(store, stage)` runs submitted callables in order on one worker thread and records
`job.queued`, `job.started` and `job.done` or `job.failed` (with the error) for each; `wait()`
returns a `JobOutcome` per job (result or error and exception) in submission order, and an exception
in one job never stops the next (anything a job raises, `SystemExit` included, is recorded and the
worker carries on). The runner's lock is held while a job runs and while any `job.*` event is
written, so a job's store writes never interleave with a `job.queued` from the caller's thread;
writes made outside the runner while jobs run are the caller's to avoid. The CLI and the upload's
ingest use it and wait for their jobs; the server's own jobs run in the Celery worker (see "Jobs on
the Django server" below). Job ids (`job-0001`, …) continue from the highest `job.queued` id in the
project's events, read at each submit under a lock every runner on the project in the same
process shares, so a later command never reuses an id. `submit(name, fn, stage=)` puts that stage on the job's events (the
runner's default otherwise).

`upload_files(flow, paths, by)` is how a person adds PDFs. It refuses a non-human id, then reads and
name-checks every path before anything is written (two files with one name, or a name already used
in `files/` by different content, are refused, comparing names case-folded because macOS treats
`A.pdf` and `a.pdf` as one file; the same content is reused under the stored name). It copies the files and
ingests each one as a job. At `gather.upload` it starts drafting as the person (unless already
drafting; awaiting review must be sent back first) and, once the library holds a paper, submits the
checkpoint with `N papers in the library: A added, D duplicates, F failed`; at any other checkpoint
it only adds papers. `literate upload <slug> FILE...` prints one line per file (added, duplicate or
failed with the reason) and exits 1 if any file failed; `literate show <slug> gather.upload` lists
the library.

### Importing a database export (`literate.ingest.exports`, `literate.ingest.imports`, H8-2)

A person who ran a search themselves imports what the database exported: RIS (Scopus, Web of
Science, IEEE Xplore), PubMed MEDLINE (`.nbib`), BibTeX (ACM) or CSV (Scopus, IEEE Xplore, PubMed).
`parse_export` reads title, authors, year, DOI, abstract and venue, and refuses a malformed file
with the record it failed on. `import_export(flow, name, data, details, by)` is allowed only at
`gather.upload` and needs the source, the query and the date of the search (platform, limits,
filters and source type are optional; PRISMA-S). Everything is checked before anything is written.
One import is one `SearchRun(kind="import")` with the file's name and SHA-256, the records as the
file held them and the person's account; its id is `import-` and 12 hex digits of the SHA-256, so
the same file cannot be imported twice. The records are merged through `dedupe` and one
`papers.merged` event carries `import_run_id`, the records identified, the duplicates (and those
within the file) and what was added; `identification()` counts each import run once, with the
databases. A PDF uploaded later becomes the full text of the imported record without one that
matches it (DOI first, else the one record with a matching title and year): an `ingest.attached`
event (not `ingest.done`) names the `import_run_id`, so it is not counted as an upload. An upload
that matches nothing counts under PRISMA 2020's other methods, unless the review has recorded
searches (#1056), which makes the uploads the databases column's papers. `literate import` and
`POST /projects/{slug}/imports` (the file as base64; `GET` lists the imports) call it, and the
search-strategy appendix lists each import's source, platform, source type, query, date, limits,
filters, file, SHA-256 and counts. On the web (H8-2b) the Gather page mounts
`web/src/features/gather/ImportExport.tsx`: the import form at `gather.upload` (the file read as
base64 in the browser) and the list of past imports at every step.

### Jobs by name (`literate.core.jobs`, `literate.api.jobs`, H10-5)

A job the API starts is a *kind*: a function registered by name with `@job_kind(name)` that takes a
`JobEnv` (the project's store and the server's `runtime_for`) and JSON arguments, and is run as
`run_job(kind, env, args)`. `literate.api.jobs` holds the kinds the routes start (`scoping.run`,
`scoping.explore`, `scoping.criteria_trial`, `checkpoint.run`, `screening.guide_draft`, `screening.rescreen`, `screening.round`,
`screening.model_check`,
`fulltext.run`, `appraisal.run`, `synthesis_plan.run`, `certainty.run`); the upload's `ingest` is in
`literate.ingest.upload`. A route checks everything under the write lock, calls `ctx.runtime_for`
so that a bad runtime or a missing key is a 422 before anything is written, then calls
`start_job(ctx, store, name, kind, args, stage=…)`. The job opens a fresh `ProjectFlow` and builds
its runtime again from the person's choice (`runtime`, `model` in the args), so it needs nothing
but its name and arguments, which pass through JSON (`job_args`) even in-process. The job manager
behind `ctx.projects` has `start(...)` and `status(slug, job_id)`; on the server it is `CeleryJobs`
(next section). The event names (`run scoping`, …) and numbering are unchanged.

### Jobs on the Django server (`literate_server.jobs`, `literate_server.celery`, H10-5)

The Django server's job manager is `CeleryJobs`. `start` (under the project's advisory write lock,
which is what keeps two web processes from taking one job id) writes `job.queued` and a `jobs` row
in state `queued`, then sends the row's id to the Celery worker (`literate.run_job`, broker
`REDIS_URL`). The worker takes the row (`running`, under `SELECT … FOR UPDATE`, so a second message
for it does nothing), writes `job.started`, runs the kind with the row's arguments, a fresh
`PostgresStore` and a runtime built from the person's choice, then writes `job.done` or `job.failed`
and ends the row (`done`/`failed`, with the result as JSON or the error). The events are the ones
`JobRunner` writes (`job_event`). The 409 on writes (`refuse_if_busy`) and `GET …/jobs/{id}` read the
row, so every web process agrees; a job reads `running` until its row ends, after its end event.
If the message cannot be sent, the job is recorded `failed` ("the job could not be queued: …") and
the request fails (500), leaving the project free.

When the worker starts (`worker_ready`), `recover()` fails every `running` row: `job.failed` with
"the worker stopped before the job ended", and when the kind drafts its checkpoint (`DRAFTS` in
`literate.api.jobs`) and the project is still drafting it, the checkpoint goes to `failed` with that
reason, so the person sees why and can start it again; what the job wrote before (records, costs)
is kept. `queued` rows are sent again (their message may have gone with the worker). A pool process
that dies mid-job (killed for memory, a crash) is replaced without a worker restart: each row keeps
what ran it (`worker`, `<hostname>:<pid>:<thread>`), and every new pool process (`worker_process_init`)
fails the running rows of its host whose process is gone (`reap_lost`), in the same way. A job's
end (its event, then its row) is written with retries on new connections for about 30 s, so a
database restart does not leave it `running`. If the database stays away longer, the process
that tried to end the job (the worker's pool process, or the web process for a job that could
not be sent) keeps trying whichever of the two writes is still owed, once a minute for two hours
on a daemon thread (`_end_later`, #513). While the row is owed it claims the row and stops if the
row is no longer in the state it had (`running`, or `queued`): recovery, or that process's next
job, ended it. Once the row has ended only the event is owed, and the thread writes the event
alone: the project is free by then, so it never fails a checkpoint, which may be drafted by a
newer run. A job that fails because it lost its database fails the checkpoint it was drafting
too, when that write gets through with the row; when recovery finds such a failure recorded only
in part (the `job.failed` event without the row's end), it fails the checkpoint with the event's
own error. Each row is claimed (`FOR UPDATE SKIP LOCKED`) before it is
recorded as cut off, so two processes never record it twice, and recovery skips (and logs) a
project it cannot record rather than stopping. This assumes
one worker service, as the compose files run. The upload's ingest still runs inside its request on
a `JobRunner` (the route waits for it), with `connections.close_all` as its `after_job`.

The web image runs `LITERATE_WEB_WORKERS` uvicorn processes (default 2) and no background job, so
it has no shutdown hook. In the tests a session-wide Celery worker runs in the test process on the
in-memory broker (`tests/api/backends.py`); no Redis is needed.

### The web UI on the Django server (`literate_server.web`, H10-6a)

`literate_server.urls` sends `/api/…` to the django-ninja API and every other path to `web_ui`, which
answers from the built UI in `LITERATE_WEB_DIR` (default the checkout's `web/dist`; the image sets
`/app/web/dist`): a file of the build at its path, `index.html` for any other path (the UI's own
pages), 404 for a missing file (a last path part with a dot, or anything under `assets/`), a path
outside the build, or any path when nothing is built (the body says how to build it). Hashed files
under `assets/` carry `Cache-Control: public, max-age=31536000, immutable`; the rest `no-cache`, with
an `ETag` so a reload is a 304. Files are read whole into the response (the build is small), not
streamed. Only GET and HEAD reach it.

The browser tests start the server with `scripts/e2e_server.py`: a new database on the Postgres of
`DATABASE_URL` (else `scripts/dev-db.sh`), `migrate`, a Celery queue of its own on Redis
(`LITERATE_CELERY_QUEUE`, named as the database, so it never takes another server's jobs), a
Celery worker and two uvicorn processes on
the fake runtime, with every `*_API_KEY` and `OPENALEX_EMAIL` removed from their environment. On
SIGTERM (Playwright's `gracefulShutdown`) it stops both and drops the database; its signal handlers
are in place before the database is created, and a second signal cannot cut the clean-up short.

`make server` exports `LITERATE_FILES_DIR=<checkout>/.run/server-files` when it is unset (after
`.env` is read), for the server and its worker; the image's default, `/var/lib/literate/files`, is
not writable on a laptop. A files folder the server may not write to answers 500 with a detail
naming `LITERATE_FILES_DIR` rather than a bare "Internal Server Error".

### Logins (`literate_server.auth`, `literate_server.accounts`, H12-1)

Django's users (`django.contrib.auth`) and database sessions (`django.contrib.sessions`). The API's
default auth is `LoggedIn`, a django-ninja `SessionAuth` that checks the session first (none: 401
`{"detail": "Not logged in"}`, whatever the method) and then, for a write, the CSRF token (Django's
`CsrfViewMiddleware` check: the `X-CSRFToken` header against the `csrftoken` cookie, and the
`Origin` against the host and `CSRF_TRUSTED_ORIGINS`; else 403). `/health` and `POST /auth/login`
have `auth=None`; log-in checks the CSRF token itself (so another site cannot log a browser in to an
account of its choosing) and Django's `login` gives a new session key and a new CSRF token.
`GET /auth/me` runs without a session so it can set the CSRF cookie (`get_token`), answering 401
when nobody is logged in. The event stream is a GET under the same auth, so `EventSource` sends the
session cookie as any request does.

`POST /auth/password` (`{current, new}`, #994) changes the caller's own password. A wrong current one is
400 (a 401 would read as "logged out") and counts toward the log-in limits (429 over them); a new one
that is the same or fails Django's validators is 400 with the reasons. `update_session_auth_hash` keeps
this session; the others hold a hash of the old password, so Django refuses them, and an event stream
open in one ends at its next re-check. This session gets a new key, so its own open stream ends then
too (logged as "session or membership gone") and the browser reconnects. The dialog is `web/src/ChangePassword.tsx`.

The web UI (`web/src/SignIn.tsx`, wrapping `App` in `main.tsx`) asks `/auth/me` one request at a
time, so two answers never race to set the CSRF cookie, and shows either the log-in form or the app
with Log out in its Menu. When that first check finds no server (no answer, or a 5xx without a body:
`OFFLINE`), it asks again by itself after 1, 2, 4, 8, 15 and then every 30 seconds, not while the tab
is hidden and at once when it is shown again (#1015); any other error waits for Try again. `api.ts` sends the token on every write and tells `SignIn` about any 401
outside `/auth/`, unless the request was sent before the latest log-in or password change; when the event stream
closes, `events.ts` makes one ordinary request so a 401 hidden by `EventSource` is told too. An
`/auth/me` answer to a question asked before a log-in or log-out is ignored. When the session ends
under the app, the form covers it and the app stays mounted, hidden and inert, so the same account
logging back in finds its unsaved text; another account gets a new app. A log-out that fails
(other than with a 401) is announced and the app stays: the person is still logged in.

Accounts are made by an admin (`adduser`, `createsuperuser`, or the admin page below); `adduser`
refuses a name kept for the agents (`literate_server.accounts.names`, `is_person`). The API tests' client (`tests/api/backends.py`) is logged in with `force_login` as
`tester` at its first request and sends a CSRF token; `backend.client(login=False)` has no session.

### The admin page (`literate_server.admin`, H12-5a)

Django's admin site at `/admin/`, one `LiterateAdminSite` registered in `urls.py` (the admin app is
installed as `SimpleAdminConfig`, so nothing is auto-discovered). `has_permission` admits an active
superuser only. Its log-in form, `LimitedLoginForm`, runs `ratelimit.retry_after`, `record_failure`
and `clear` as `POST /api/auth/login` does (a right password for a non-admin is refused but not
counted); the site's `login` turns a refusal into 429 with `Retry-After` and records `login`,
`login-failed` or `login-refused` with route `/admin/login/` (`RecordWrites` covers `/api` only).
The site's `logout` records a `logout` row with route `/admin/logout/` for a POST that logs
someone out. Registered: users (Django's `UserAdmin` with forms that refuse reserved names; its
change form and `delete_view` refuse to deactivate or delete the only active owner of a project,
`members.only_owner_of`, and it has no bulk delete, #577), `Membership` (a form
and `delete_view` that call `members.leaves_no_owner`, the check behind the API's 409; no bulk
delete), `Activity` (no add, change or delete permission) and `LoginFailure` (list and delete).
Every `ModelAdmin` but the activity's logs its adds, changes and deletes through `Recorded`, which
appends an `admin` row with the route `<verb> <app.model> <pk>: <str(obj)>`, never field values.

The admin's static files are served by WhiteNoise (right after `SecurityMiddleware`) under
`/static/`, found in the installed apps at start (`WHITENOISE_USE_FINDERS`), so there is no
`collectstatic` step and the image is unchanged. The web UI's catch-all excludes `admin/` and
`static/`; Vite's dev server proxies both. The header shows an "Admin" link when `/auth/me` says
`admin`.

### Feedback (`literate_server.feedback`, H12-5b)

The `feedback` app owns one table, `feedback` (created, user (FK, `PROTECT`: an account with
feedback is deactivated, not deleted), project slug or blank, page (the web UI's path, without a
query string), text, kind `problem`/`idea`/`other`, status `new`/`read`/`done`).
`POST /api/feedback` (`literate_server.routes.feedback`, any logged-in person, CSRF as every write)
takes `text` (1–5000 characters after trimming), `kind`, `page` (at most 500) and `project`, and
answers 201 with the `id`; bad input 422. The user is the session's (a `user` in the body is ignored;
the body has no `by`, so `actor` leaves it alone). A project named must be one the caller can see
(`members.role_of`), else the project routes' 404. Each user may send 20 an hour, counted from
their own rows (no table of its own): over it, 429 with `Retry-After`. `RecordWrites` records the
write (route `/feedback`) and, reading no body, never the text. The admin lists it
(`admin.FeedbackAdmin`): newest first, filters by status, kind and project, search on text and
username, every field but `status` read-only, no add; its `str()` (in the `admin` activity rows)
names kind, sender and time, never the text. The web UI's `Feedback.tsx` is a header button (and
one on `/data-use` when logged in) opening a dialog (kind, text with a character count, Send,
Cancel) that sends `window.location.pathname` and the open project; focus goes into the dialog,
Escape or Cancel closes it and focus returns to the button. `GET /api/data-use` says, in
`feedback`, that the text is kept in the server's database and its nightly backups and is never sent to a model provider,
and that each note may also be emailed to the server's admin when the server is set up for it.

Each saved note is emailed to the admin (#989, `literate_server.feedback.mail`) when
`LITERATE_FEEDBACK_EMAIL` is set: the task `literate.email_feedback` is queued on commit, sends from
`DEFAULT_FROM_EMAIL` (Reply-To the author), retries 4 times (60 s, doubling), and logs only the
note's id and the error's type and SMTP code.

### Members and roles (`literate_server.members`, H12-2a)

A project has members (`store.Membership`, table `members`: project, user, role `owner`,
`reviewer` or `read-only`), on the server only: the CLI and the folder store have none. The API's
default auth is `members.Member`, which runs `LoggedIn`'s checks and then, on every route under
`/projects/{slug}`, reads the caller's role into `request.role`: a non-member (or a missing project)
gets the store's own 404 `no project '<slug>'`, so a project's existence is not revealed; a
`read-only` member may only GET (the event stream included); a `reviewer` may also write, except
the owner-only routes (`members.OWNER_ONLY`: deleting the project, managing members); an owner may
do everything. A superuser counts as an owner of every project. `POST /projects` makes the caller
the owner, and `GET /projects` lists only the caller's projects. An open event stream re-checks the
session (Django's `get_user` on the session row) and the membership every 15 s
(`members.StreamGuard`) and ends when either is gone. A project made before H12-2 has no members:
only superusers see it until an admin runs `python -m literate_server addmember <slug> <user>
<role>`. In the API tests, a project built through `ProjectFlow.create` or `backend.create` is owned
by `tester`; `backend.own(slug, user, role)` gives others a role.

The members routes (`literate_server.routes.members`, H12-2b): `GET /projects/{slug}/members` (any
member: the members, and the caller's own `role`), `PUT /projects/{slug}/members/{username}` (body
`role`; adds or re-roles) and `DELETE` of the same path (owners only, by `OWNER_ONLY`). Removing or
demoting a project's last owner with an active account answers 409; an unknown or inactive account
404 on `PUT` (an inactive member can still be removed). The `role` beside `members`, and in `GET
/projects/{slug}`, is always the caller's own role. `GET /users` gives the active accounts'
usernames (no emails) for the web UI's picker, to anyone logged in. `GET /projects/{slug}` also
gives the caller's `role`. The web UI (`web/src/features/project/Members.tsx`, opened by the Members
button of the stage header) lists the members; an owner adds, re-roles and removes them. For a
read-only member, `CanWrite` (`web/src/access.ts`) is false and every `useCanAct(person)` with it:
approve, run, upload and the other writes are disabled and the chat has no message box.

### Attempts (`literate_server.routes.attempts`, `Store.branch`, H13-4a)

An attempt is a separate project branched from another, so a person can try other queries,
criteria or questions and return to the earlier project unchanged (SPEC §7 H13-4).
`POST /api/projects/{slug}/attempts` (body `by`, `name`, optional `note`; an owner or reviewer of
`slug`: read-only 403, non-member 404, by `members.Member`) holds the project's write lock (refused
while a job runs) and, in one transaction, calls `PostgresStore.branch`: a new `projects` row
`<root>-attempt-<n>` (`root` the family's first project, `n` the lowest free number) with
`attempt_of` and `branch_point` (the original's last event number), a copy of every row of the
original's record tables (`postgres.COPIED`: the eight logs, events up to the branch point,
document versions, papers, page text, search runs, notes, uploads, attachments, report artefacts;
not jobs) and of its config and meta (new slug, name and `created`), then one `attempt.started`
event (`data`: `from`, `point`, `note`). The log and version tables are held under their
per-project locks while they are copied. Uploaded bytes are shared, not copied: the copied rows
point at the original's content-named files on the volume, which no store changes or deletes.
The original's rows are only read (rule 3), and nothing written to either reaches the other. The
original's members are copied with their roles, and the caller becomes an owner. Making an
attempt calls no model and moves no stage; the attempt starts at the original's checkpoint.
It answers 201 with the attempt's family entry.

`GET /api/projects/{slug}/attempts` (any member) gives the family, `{"root", "projects"}`: the first
project, then every attempt made from it or from one of its attempts, breadth first, each `{"slug",
"name", "made_by", "made_at", "parent", "point", "checkpoint", "status"}` (`made_by`, `parent` and
`point` are `null` for the first project; `checkpoint` and `status` are the stored meta's). Projects
of the family the caller is not a member of are left out (`root` is `null` when that is the first
one). `GET /api/projects/{slug}` adds `attempt_of`: `{"slug", "point"}` or `null`. `GET
/api/projects` adds `attempt_of`: for each listed attempt, the slug of the project it came from
(H13-4b). The web UI (`web/src/features/project/Attempts.tsx`, H13-4b): an "Attempts" button beside
the open review's name opens a dialog with the family, nested by parent, each with who made it, when
and its stage; choosing one opens it. An owner or reviewer starts an attempt there (name and
optional note) and lands in it; a read-only member sees no Start button. An attempt shows "attempt
of <original>, from event N" beside its name in the header and on its card (the label's `title` has
the words in full, for when the header cuts it short), and the project list puts attempts under
their original. The folder store of the CLI cannot branch: `ProjectStore.branch` raises
`AttemptsNotSupportedError` before writing anything. Migration `store/0006_attempts` adds the two
nullable columns to `projects` and changes no row.

### `by` is the logged-in user (`literate_server.actor`, H12-3)

The `literate.api` functions and the CLI take `by` as before (the CLI's `--by`). On the server,
`actor.record_the_session_user`, run once by `create_api` after every route is registered, wraps
each operation that takes `by` (a `?by=` query parameter, or a body model with a `by` field: found
from the operation's signature, inside `X | None` and `Annotated` too) so the handler gets the session's username as `by`, whatever the
client sent. A different name is ignored rather than refused (`decisions/562.md`).
`tests/server/test_actor.py` checks every such route is wrapped and that no route takes a body the
wrapper cannot read (a `dict`). A username that is not a person's id cannot act: the reserved names
(`agent`, `system`, `auto` without the eval flag) are refused by the core's checks as a typed one was
(409 or 422); the others (`…-agent`, `literate-cli`), which the core does not refuse on every route,
get 403 from the wrapper. `adduser` creates none of them, though `createsuperuser` can. The web UI has no name box: the person
is `GET /api/auth/me`'s username (`App.tsx`), shown in the header, and the `literate.person` key is
no longer read. A blind screening's adjudicator is whoever is logged in; a second person logs in
as themselves (the systematic journey's `lee`, in a second browser context).

### Who did what (`literate_server.activity`, H12-4b)

The `activity` app owns one table, `activity` (time, username or blank, client address as
`ratelimit.client_address` gives it, kind, project slug or blank, method, route as the API declares
it, status). One middleware, `activity.record.RecordWrites` (after Django's authentication), records
every POST, PUT, PATCH and DELETE under `/api` once the response is made: kind `write`, or `login`,
`login-failed`, `login-refused` (429), `logout`, `password-changed` and `password-refused` for the auth
routes. It reads the session user
before the view (so a log-out still names who left) and never reads a body; the log-in route leaves
the username it was given on the request, and a failure keeps it only when that account exists, so
a password typed into the name field is never stored. `adduser` and `addmember` call
`activity.record.record` themselves (method blank, route the command line, status empty). A row
that cannot be written is logged, never raised. Rows are append-only from the app (the model and
its queryset refuse update and delete); `record.prune`, run by `pruneactivity`, deletes the rows
older than `LITERATE_ACTIVITY_DAYS`. `python -m literate_server activity` prints them, newest first.

### Where your papers go (`literate_server.routes.data_use`, H12-4b)

`GET /api/data-use` (any logged-in person) is built at each request from the running server's
config, so it cannot go stale: the ready runtimes of `literate.api.config.server_config` (the
scripted fake excluded) with each one's host (`OPENAI_BASE_URL` or `literate.api.config`'s OpenAI
address for `openai` and `codex`, `ANTHROPIC_BASE_URL` or its Anthropic address for `anthropic` and
`claude_agent_sdk`, `LITERATE_LOCAL_BASE_URL` for `local`) and model names; what each stage sends
(`data_use.STAGES`, a fact of the code); that no paper data and no query is sent to any database
(`data_use.NO_DATABASE`; before #974, the databases that could run, with their hosts);
`LITERATE_FILES_DIR`, the database's host and `BACKUP_BUCKET`;
and `LITERATE_DATA_POLICY` (text, or the path of a file) as is, or a "not written yet" line. Never
a key or a URL's credentials. The web page is `web/src/DataUse.tsx`, served at `/data-use` outside
`SignIn` (`main.tsx` picks it by path), so the log-in page can link to it; without a session it says
to log in.
The page also names the host of each of the person's own model connections, and with `?project=<slug>`
(a project they can see; the header's link adds the open project) the connections that project runs
on (the review's and each task's, #1057), each only while its owner owns the project (runs are refused otherwise, #615), and every connection a
model check of the project used, with the note that a check sent titles and abstracts there (H13-6c,
#621): whoever owns it now, and after it is deleted, from the host the `model.checked` event
recorded (`connection_host`). Such a provider carries the connection's name in `connection` (`null`
for the server's own runtimes).

### A person's own model connections (`literate_server.connections`, H13-6a)

**Per-task connections (#1057).** `ReviewConfig.tasks` maps a task to one of the owner's
connections. The seven tasks (`literate.core.tasks.TASKS`) are scoping with search queries,
screening, full-text screening, extraction, appraisal, synthesis and report, and chat. A run with
no runtime or model of its own uses its task's connection, else the review's
(`runtime_for(..., task=)`). A job's task comes from its kind (`JobEnv.kind`, set by `run_job`),
and the cost estimate's from its run. `PUT /projects/{slug}/config` keeps the stored tasks when
`tasks` is left out, and checks each newly named one as it checks `connection`. An attempt drops
the ones its maker does not own. `GET /config` lists the tasks and their labels.

A `ModelConnection` row belongs to one user: a name (unique per user), a kind (`openai`,
`openai-compatible`, `anthropic`), a base URL (`openai-compatible` only), a model, the API key as a
Fernet token (`key_token`, encrypted with `LITERATE_KEY_SECRET`, `connections.secret`; a
comma-separated list rotates it) and its last four characters, and optional prices per million
input and output tokens. `GET`/`POST /api/connections` and `PUT`/`DELETE /api/connections/{id}`
work on the logged-in user's own rows only (another's is 404). They parse the body themselves so a
refusal names fields, never values; no answer, log line or activity row holds the key. An
`openai` or `anthropic` connection needs a key (so the server's own is never used for it); a key
without the secret is refused with 422. On update the key changes only when one is sent (`""`
removes it). `POST /api/connections/{id}/check` (#1043) tests the owner's connection: its
address is checked again, its key decrypted, and the provider asked for its model list with that
key (as `POST /config/llm/check` does with the server's), so it spends no tokens; the answer is
the same `LlmCheck` and never holds the key. `POST /api/connections/models` (#1054) lists the models
for the form's dropdown. It takes `kind`, `base_url`, and a typed `api_key` or the
`connection_id` of one of the person's own connections whose saved key is used (404 for another
person's). The address is checked as saving checks it. `config.list_models_with_key` answers
`{active, reason, models}`, at most 200, with OpenAI's non-chat models (`NOT_CHAT`) left out. The
route is registered before `/connections/{connection_id}`, which would otherwise take `models` as an id.

A review's `config.yaml` names one by id (`connection`). Only an owner of the project may name a
connection, and only one of their own (`routes.config.may_name`, 403/422); a reviewer saving the
config may keep it. The review's LLM dialog (`web/src/features/project/LlmConnection.tsx`, H13-6c)
lets an owner name one of their connections or clear it; while one is named it says runs use it and
disables the provider and model fields, and a reviewer sees it and cannot save. When a run names no
runtime or model, `runtime_chooser` asks the server's `connections.lookup.connection_for` for it:
the row must still belong to an owner of the project, its address is checked again and its key
decrypted (the only place a key is decrypted). It is built with the existing adapters
(`literate.runtime.connection.ModelConnection.options`): `openai` and `anthropic` with the key and
model, `openai-compatible` on `local` with its address. The tracker gets the connection's prices for
its model. The cost estimate reads the row without its key: priced rows say `price_source:
"connection"`, a row without prices `"unpriced"` (priced from the table or the fallback as a guess,
`fits` only `maybe`), and a free one (zero prices, or an unpriced OpenAI-compatible server listed in
`LITERATE_MODEL_HOSTS`) `"free"`.

The base URL is user-supplied, so `connections.address.check_address` guards the server's network
(`decisions/608.md`): link-local, multicast, reserved and unspecified addresses and the cloud
metadata names are always refused; loopback and private addresses only for hosts the admin lists
in `LITERATE_MODEL_HOSTS`; every address the name resolves to must pass, at save and again at run. The same check guards the
server's other user-supplied addresses (H13-6a2): a review's `local` `base_url` (`PUT
…/config`, when it changes, and again when a run builds the runtime, through `runtime_chooser`'s
`check_address`) and `POST /config/llm/check`'s `base_url`; both answer 422.

The web's "Model connections" button (`web/src/features/project/ModelConnections.tsx`, H13-6c), in
the header of every page for a logged-in person, opens a dialog over these routes: the list
(provider, host, model, "key ending abcd" or "key saved", prices), add, edit and delete (after a
second click), and Test (`POST /connections/{id}/check`), which also runs after each add or save,
the newest answer shown (#1043). Each row also has a Model select (`RowModel`, #1061), filled from
`POST /connections/models` with the connection's id; choosing one sends the whole connection again
with only the model changed and no key, then tests it. Without a list it shows the model as text.
The answers are kept in a module store for the page's life (`useSyncExternalStore`), so a test
still answering when the dialog closes is shown when it opens again. The review's LLM connection dialog reuses its `ConnectionForm` to add
a connection where it is chosen, and tests the chosen one the same way. The key field is a password field, empty on edit (empty keeps the saved key; a
checkbox removes the key of an OpenAI-compatible one) and cleared after each try; a refusal is shown
in the server's words.

## HTTP API (`literate.api`, H1-4a; on Django since H10)

The routes' logic is in `literate.api` (no web framework); the Django server declares them under
`/api` (`literate_server.routes`, `docs/port/routes.md`). Until H10-6b a FastAPI app
(`literate.api.app`, served by `literate serve`) declared them too. Routes: `POST /projects` (like `new`), `GET /projects`,
`GET /projects/{slug}` (like `status --json`, plus `job`: the queued or running job, during which writes are refused, or null), `GET /projects/{slug}/checkpoints/{checkpoint}` (like
`show --json`), `POST .../approve` and `POST .../send-back` (body `by`, and `note`),
`PUT /projects/{slug}/checkpoints/scoping/protocol` (body `by`, `text`; like `edit`),
`GET /projects/{slug}/chat?limit=` and `GET /projects/{slug}/events`. `status_view` and `draft_view`
build the same JSON the CLI prints with `--json`, and a test compares them. Approve, send-back and
edit go through the flow and the machine, so the human-only rule is the machine's; no other route
writes a checkpoint. Errors are `{"detail": <message>}`: 404 unknown project, 409 refused transition
or existing project, 422 invalid input, 500 a store that cannot be read or written. Several web
processes may serve one project, so every write route holds its project's write lock, a Postgres
advisory lock (`literate_server.locks`; built inside it, the flow replays the log it then writes):
two approvals sent at once are decided in turn and the second gets 409. Reads that build the
machine (which can repair the project's metadata) or need a consistent view, such as the status
route and `GET /imports`, take the lock without the busy check; the lock column of
`docs/port/routes.md` says which; other reads take none. A
write while a job of the project is queued or running is refused from the `jobs` table
(`CeleryJobs.refuse_if_busy`, see "Jobs on the Django server" above). On the folder store the CLI
uses, `ProjectStore.update_meta` re-reads `project.yaml` and merges under a per-project process lock,
so a store object opened earlier never writes stale fields back.

`GET /projects/{slug}/events` is server-sent events read from the store's event log
(`Store.read_events_since`; on the server the Postgres `log_events` table, the source of truth, so
events a job writes in the Celery worker appear too): every event as a message with `id` = its
number (the row's `seq`), `event` = its `kind` and `data` = the record, then new events as they are
written (polled every 0.5 s; only complete records are read). `after=N` or `Last-Event-ID: N`
resumes after event N; `follow=false` ends after the existing events. A followed stream with no new line for
`HEARTBEAT_SECONDS` (15 s) sends `event: ping` with no `id`, so a client can tell a live stream from
a dead one without moving its `Last-Event-ID` (#256).

### Running scoping and the chat through the API (H1-4b)

`POST /projects/{slug}/checkpoints/scoping/run` (body `request`, `question_files` already in `files/`,
`runtime`, `model`) makes the same checks as `literate run scoping` under the project's write lock
(checkpoint and status 409; unreadable lists, unknown runtime, missing API key 422; a bug in a runtime
factory 500), then starts the `scoping.run` job (`start_job`; the Celery worker runs it, see "Jobs on
the Django server" above), answering 202 `{job_id}`. `GET /projects/{slug}/jobs/{job_id}` reports
`running`, then `done` (the `ScopingOutcome` as `result`) or `failed`. While the job is queued or
running every write route for that project, a second run and the chat answer 409, so nothing
interleaves with the job's writes.
Status still answers during a run (it takes the lock but not the busy check); if its machine
repairs the metadata from a replay a moment older than the job's last transition, only the stage
cache lags, and the next open repairs it from the log (`update_meta` never writes other fields back).
`POST /projects/{slug}/chat` (body `text`, `paper`, `runtime`, `model`) runs one `chat_turn` under the
write lock (404 for a `paper` not in the library, 422 for a calibration paper nobody has answered yet) and returns `ok`, `reply`, `proposed` (with the command), `stop_reason`, `reason` and `cost_usd`; a
failed turn is 200 with `ok: false`. `create_api(..., runtime_factory=)` (`literate_server.api`) lets tests use the fake runtime.
## Web UI (`web/`, H1-5a)

React + TypeScript + Vite, no router or state library (AGENTS §4). `web/src/api.ts` is a typed client
for the API (every call to `/api/*`, which Vite's dev server proxies unchanged to the Django server,
`make server`, and which Django serves under the same path in the image; errors carry the API's
`detail`, the server's validation lists joined into one message). `App.tsx` holds the person's id (kept in
`localStorage`, editable in the header), the project picker (the address names the chosen project: Routes, below) and the
new-project form. `StageView.tsx` is screen 1 of SPEC §3.9: the current checkpoint and status, the
project settings at `project`, the latest protocol (version and YAML) at `scoping`, the send-back
notes, and, only while the checkpoint awaits review and a person's id is set, Approve, Send back (with a
note) and Edit protocol (saved as a new version; an invalid protocol keeps the text and shows the
API's message). The UI has no "auto" approver; the API and the machine still decide.

The protocol is written and edited with a form (H1-12b, `ProtocolForm.tsx`, logic in
`protocolEdits.ts`): review question, research questions, questions (answered from each paper or
across them, answer type, categories, research questions served) and the criteria, each list with add,
remove and move. It starts from the scoping view's `protocol` fact (the protocol as JSON; absent when
the file cannot be read, and the form then opens as text) and saves the protocol as JSON, which the
server reads as YAML. Ids are never renumbered: a new item takes the next free id, so records follow
unchanged items across versions (H1-11a). "Edit as text" shows the stored file for anything the form
does not cover. The same form serves **Write the protocol yourself** (scoping before any draft, or
after a send back or a failure; H1-12a), Edit protocol, and Amend the protocol (with its reason).

Tests (Vitest, jsdom, Testing Library) stub `fetch`; none needs the API or the network.
`make web-check` (part of `make check`) runs `npm run lint && npm run build && npm test`; `make setup`
runs `npm ci`; CI installs Node 24.

### Routes (`web/src/routes.ts`, H14-1a)

The route table of SPEC §3.9 in code, and the contract the rest of H14-1 builds on. A `Route` is
`home`, `review` (a `slug` and a `stage`, `null` for the stage the review is at), `protocol` (a
`slug`: the review's protocol page, `/reviews/<slug>/protocol`, read before the stage ids, H13-7b),
`data-use` or `not-found` (with the path that matched nothing). `parseRoute(pathname)` reads a path and
`routePath(route)` writes one; each undoes the other, the slug is encoded as one part of the path, and
a trailing slash makes no difference. A stage in a path is checked against the known stage ids only:
whether the review's type uses it, or has reached it, is decided by the page, which has the status.
`legacyHashRoute(hash)` reads the review an old link names (`/#demo`). `navigate(route, { replace })`
changes the address with the History API (no page load) and `useRoute()` gives a component the
current route, following `navigate`, Back and Forward. `linkProps(route)` gives an `<a>` its `href`
and a click handler that leaves modified clicks to the browser, so a page opens in a new tab.
There is no router library (`decisions/589.md`). The server needs no change: it already answers
`index.html` for every path outside `/api`, `/admin` and `/static`.

The app renders the page of the current route (H14-1b). `main.tsx` shows the data-use page outside the
log-in and everything else inside it. `App.tsx` takes `useRoute()`: the home page, a review
(`StageView` and the chat, with the route's stage as the stage shown), a review's protocol page
(`ProtocolPage`, under the review's header and with no chat beside it), or "Page not found" with the
path. Opening a review, choosing a stage and going home all call `navigate`, so Back and Forward move
between them without a page load. An old link (`/#demo`) is rendered as its review at once and its
address is replaced with `/reviews/demo` in the same history entry, also when the hash is typed while
the app is open. `StageView` decides what an address's stage means for this review: a stage the
review's type does not use calls `onStray`, and `App` replaces the address with the review's own and
a note says so; `done` before the review is complete shows the stage the review is at and keeps the
address, because the last approval asks for `done` before the status has reloaded.

### The frame (H14-1c1)

Every stage of a review is shown in one frame, in the Ink look the owner chose (a dark navy frame
around a light work area, teal accents, one sans-serif face; the colours are the variables at the top
of `index.css`, and `colours.test.ts` checks their contrast against WCAG 2.1 AA). The header
(`App.tsx`) has the logo, an "All reviews" link and the review's name; the name is styled as the
title but is not a heading, so the stage's title stays the page's one `h1` (`decisions/667.md`). Under
it `StageView` renders the line of facts (`.facts`, a group named "About this review": checkpoint and
status, protocol version, papers, spent, the LLM pill, Members), the stages as a list down the left
(`.rail`) and the work area (`.stage-column`). They are grid items of `.workspace` because `.stage` is
`display: contents`, so the state stays in `StageView`. Under 880px the stages are a row above the
work area. The header is one line at every width, the account's controls in its Menu (#1038);
`web/e2e/narrow.e2e.ts` checks both. The accent (teal) marks
highlights and "your turn"; failures, warnings in words and exclude decisions use `--bad` (red), so
an exclude never looks like an include. The logo, "All reviews" and the review cards on the home page are links (`linkProps`), so
a review opens in a new tab. The web UI loads no font from another host.

The agent panel (H14-1c2) is the frame's right column on every stage: `ChatPanel.tsx` renders
`aside.chat.docked` ("Project chat"), and `.workspace:has(.chat.docked)` gives it one column of 20
to 25.5rem, so the frame does not move between stages. "Hide chat" in the panel's heading collapses
it to the "Chat" button (which counts the agent's new messages) and the work area takes the width;
the choice is kept in `localStorage` (`literate.chat.hidden`) across reviews and reloads, for every
stage but Filter and Review (below). With no choice made the panel is shown on those stages, except
in a window under 880px, where there is no room for a column: there it starts hidden and opens over
the page. Opening it from the button puts the cursor in the message box; loading a page does not
move focus. A storage that cannot be read or written means the default, never an error.

On Filter and Review, whose screening queue and answer grid need the width, the panel starts hidden
(H14-1g, #845, the owner's decision): one click opens it. The choice there is kept apart, in
`literate.chat.hidden.cramped`, so hiding it on Review does not hide it on Synthesis, and opening it
on Filter keeps it open on Filter and Review. What is on screen when a stage shows the panel counts as
read, and only the Chat button puts the cursor in the box; a stage change never moves focus.

### Page code on demand (`web/src/components/onDemand.tsx`, H14-3a)

The Project and Scoping pages come with the app; every other stage's page is a file of its own in
the build, fetched the first time the page is drawn: `const FilterPage = onDemand(() =>
import("./FilterPage"))`. `onDemand` wraps `React.lazy` with a `Suspense` of its own, so the loading
lines show in the page's own place and nothing beside it is blanked; a later visit draws the page
at once. `StageView.tsx` loads Gather, Filter with Full text, Review, Appraisal, Synthesis and the
Downloads panel this way, and `App.tsx` the protocol page. Measured on the build (#803): the first
script went from 588 kB to 368 kB (170 kB to 110 kB compressed); the pages are 5 to 65 kB each. A new
page that is not where a review starts should be loaded this way too.

A page whose file cannot be fetched (the connection dropped, or the app was deployed again after the
tab was opened and the old file name is gone) does not take the app down: a boundary inside
`onDemand` shows "This part of the page could not be loaded" in the page's own place, with **Try
again** (a new fetch: Chromium fetches the file again, checked in a browser for #807) and **Reload
the app**. After Try again, focus goes to the page's place, since the button that had it is gone;
the place is a flex column that passes on `flex: 1` and `min-height: 0`, so a page that scrolls on
its own (the protocol page) still does. Everything outside that place stays as it was, including
anything typed and not saved. Only a failed fetch is caught there; an error thrown by the page
itself goes on to whatever is above it.

### A folder per feature (`web/src/features/`, H14-2e, #861)

A feature's pages and panels, their stylesheets, the modules only they use and their tests live in
`web/src/features/<feature>/`. There are eight: `project` (settings, connections, members,
attempts), `scoping` (the interview outline, directions, the criteria trial, the protocol, its form,
its page and amendments), `gather`, `filter` (with full text, dual screening, the guide, learning
rounds and checks), `review`, `appraisal`, `synthesis` (the plan, certainty, the report and its
citations, the reporting details, the downloads and their viewers) and `chat`. What more than one
feature uses stays where it is: `components/` (shared components) and `data/` (loading), and at the
top `App.tsx`, `main.tsx`, `routes.ts`, `api.ts`, `access.ts`, `stages.ts` and the small modules
every page reads (`reviewConfig.ts`, `CostEstimate.tsx`). A module moves with its feature only when
no other feature imports it.

### Loading data (`web/src/data/useLoad.ts`, H14-2a)

A component that shows something from the API loads it with `useLoad(key, load, { revision })` and
gets `{ data, error, loading, reload }`. The key says what is loaded (`"reports:demo"`): a new key
drops the data and loads again, and a null key loads nothing. A changed `revision` or a call to
`reload()` loads again and keeps the data on screen until the new answer arrives; a reload that
fails keeps the data and sets `error` (the API's own message). An answer that arrives after the key
changed, or after the component is gone, is ignored. `useProjectLoad(slug, name, load, { on })` is
the same for something of one review, loaded again when the review records an event `on` answers
true for, on the review's one event stream. There is no cache and no library (`decisions/694.md`).
`ReportsPanel`, `Members`, `LearningRounds`, `GapAnalysis`, `SynthesisPage`, the Attempts and model
connections dialogs and the Filter page load this way (H14-2a, H14-2b, H14-2b2); the other large
pages follow, and a new page should start with it rather than a hand-written effect. A component
that also acts keeps an action's failure in its own state and shows `failed ?? loaded.error`, so a
refused action is never hidden by a load that worked, and a load's error goes with the next load
that works.

The server's own config (`GET /api/config`) is the one thing several components on a page all
need, so it has a shared loader: `loadServerConfig()` in `data/serverConfig.ts` gives every caller
the same request, once per page load (#197), and forgets a request that failed so the next caller
asks again. The LLM bar, the Configuration panel and the model check use it.

### Shared components (`web/src/components/`, H14-2c)

`Dialog` (H14-2c1) is the one dialog over the page: `<Dialog title wide busy ownFocus onClose
onSubmit>`. It draws the backdrop and the `.modal` box, names the dialog by its heading, and holds
the rules every dialog shares. The cursor starts on the heading unless the caller places it in a
field (`ownFocus`). Tab stays inside: from the last control to the first, and Shift+Tab from the
first control or the heading to the last, so the page behind is never reached (#593). It listens on
the window, so Tab is also caught when focus has fallen out of the dialog (the button just pressed
was disabled or removed, or plain text was clicked); a radio group counts as one stop, as in a
browser. Escape or a click on the backdrop closes it; a selection that starts inside and ends on the
backdrop does not, and nothing closes it while `busy`. With `onSubmit` it is a form. Closing gives
focus back to what had it when the dialog opened (the button that opened it); if the caller's own
field cannot take the cursor (it is disabled), the heading takes it. A caller renders the dialog
through a portal when it is opened from inside the header. Every centred dialog uses it (Attempts,
model connections, Feedback, LLM connection, databases, budget: H14-2c1, H14-2c2); a new dialog
should too. The focus rules are in `components/focus.ts`, for a panel with markup of its own:
`useTabInside(box, fallback)` keeps Tab inside the box while it is mounted, and `useFocusBack()`
gives focus back, on closing, to what had it when the component was first drawn. Only the box on top
acts (`onTop(box)`): of the open boxes with no other open box inside them, the one that opened last.
It keeps Tab and answers Escape, so one key never acts on two layers; the one under it takes over
again when it closes. A frame is a Tab stop, and because keys pressed inside a frame never reach the
page, a box that holds one puts a `TabEdge` at each end: focus leaving the frame lands on the edge,
which sends it round. The paper viewer uses all of these (#762): Tab goes into the PDF, the
scrolling text of the Text tab is a stop of its own, and `web/e2e/scoping.e2e.ts` checks the move
into the frame in a browser. The evidence panel and the appraisal judgement panel do too (#762):
`useTabInside`, a `TabEdge` at each end (both can show the PDF), and `useFocusBackAcross(chain)`,
which gives focus back to the cell that opened the first panel even after Next, Previous, `j`,
`k` or a recorded answer drew the panel anew (the panel carries `data-focus-chain`; while one is
on the page the next keeps its opener, wherever focus is). Their paper text (`PaperSource`'s
`.page-text`) is a stop of its own, and a closed `<details>`, such as the paper's note, is one
stop, its summary: `tabStops` leaves out what it hides.

`Tabs` (H14-1d) is a row of tabs over parts of one page, with `TabPanel` for each part: `<Tabs label
prefix tabs selected onSelect>`. Left, Right, Home and End move between the tabs and select; the row
is one Tab stop; a tab can carry a count. Panels stay mounted while hidden, so a form left open under
one tab is there on return. The Scoping page uses it while scoping is the stage in hand: **Protocol**
(the interview outline, the draft, the criteria trial, "Write the protocol yourself" and the edit
form), **Directions** (the directions card, which says so when none were explored) and **Sources**
(the person's papers, with their count on the tab). The decision bar stays under every tab. In
`StageView` the parts' wrapper (`Part`) is always the same element, with or without the panel's
role, so an open form is not drawn anew when the tab row comes and goes with the stage looked at.
The Scoping page after scoping is over, and the Project page, have no tab row.

**Styles (H14-2d0).** A component's styles go in a stylesheet next to it, imported at the top of
the component: `Thing.css` beside `Thing.tsx`, with `import "./Thing.css";`. A new page should not
append to `index.css`: every PR editing the end of that file is what made parallel PRs conflict.
`index.css` keeps the colour variables, the base rules for elements and what several pages share.
`main.tsx` imports `index.css` before anything else (`main.test.ts` holds that), so in the built
stylesheet the page-wide rules come first and a component's rule wins over a page-wide one of the
same weight. Class names are global, so a component's classes carry its own name
(`.protocol-page` in `ProtocolPage.css`; the dialog's `.modal` names are kept from before the
component). `ProtocolPage.css` (H13-7b), `components/Dialog.css` and `StageView.css` are the ones so far; the
existing rules leave `index.css` feature by feature with the folder moves.

### Scoping with a draft to check (H14-1e, #834)

While Scoping is the stage in hand and its drafted protocol awaits the person's check
(`checking` in `StageView.tsx`), the page follows the Ink mock-up's "Draft to check": the
next-step box gives way to one line on what to do and a trail of scoping's three steps (Talk it
through, Check the draft, Approve); **Edit protocol** is in the head of the protocol it edits
(`ProtocolDocument`'s `actions` slot); and the decision bar is one line, `.dock.slim`: Approve
scoping, the note for the agent, Send back, with "Your approval is recorded with your name." under
it. The other states and stages keep the next-step box and the two-row bar, except the three below.
The styles are in `StageView.css`.

### Review, Appraisal and Synthesis: the work first (#964)

These three stages (`WORK_FIRST` in `StageView.tsx`) open on the paper, the judgements or the report.
The title and the stage's progress are one line, the page's steps are a line of text with their counts
folded (`MoreCounts`), and the next-step box is left out once there is something to check. What still
blocks approval is said in the decision bar (`.dock.work`), beside Approve: the page draws `Blockers`
as before, and `DecisionSlot` (`Workbench.tsx`) says where; without a slot it is drawn on the page, as
on Filter. While the page loads, `LoadingWork` keeps its room; Synthesis draws the report together with the plan,
the certainty and the reporting details above it, once each has loaded or failed to.

### Review, paper by paper (#1013)

`PaperReview.tsx` draws the list of papers, the paper and its answers. The list and the drop-down are both in the
page and `index.css` shows one of them, by the page's width (`.screen-page` is the container). `paperState` in
`reviewView.ts` says what a paper waits for; it and `needsFirst` leave out a hidden calibration answer's failed
quote check, which would otherwise be told by a word or by the paper's place. The order is kept until a paper
starts to need the person, so a save moves nothing.

### Appraisal's table (#1019)

`AppraisalPage.tsx` draws a small cell per judgement. The judgement in hand (`JudgementBeside`) is always in the page
and `AppraisalPage.css` shows it where the page has 62rem; `hasSide()` asks whether it is on screen, and that decides
whether a cell, `j`/`k` or "Go to the next" fills it or opens the panel beside the paper. `useSteadyOrder`
(`components/steadyOrder.ts`, shared with Review) keeps each study's place through a save.

`StudyReview.tsx` (#1026) shows the same judgements study by study, in Review's columns: `WorkList` or `WorkPicker`
(`components/WorkList.tsx`), the paper, and the study's judgements. `AppraisalPage` keeps the order, the judgement in
hand and the keyboard for both views; the open form is `StudyReview`'s, and holds its study in place.

### The Search queries panel (#963)

`web/src/features/gather/SearchQueries.tsx`, first on the Gather page, above Upload and Database exports (#1046), asks
the agent for one query per database picked (query help, #958); the person runs them. Databases, their
syntax and their export notes come from the server's answer only. "Import results" passes the query and
the database to the import form (`ImportExport.tsx`). It follows the running draft, whoever started it, and
is read again when any job ends or the review moves. Past Upload a saved plan is read-only.

A person's edits (#1004) are held with the plan version they were made on, which stays on screen until they are
saved, cancelled or moved onto a newer version; they outlive leaving the page, not reloading it. A save sends every
query with `was` or `add`, and the version as `base_version`.

### Refreshes while a job runs (#986)

A page reads again after a burst of events (`useProjectBursts` in `web/src/events.ts`, one set of timers
per review, so everything on the page is told together). `api.ts` counts the review's reads under way
(`data/reads.ts`; a job's polling is not counted), and a burst waits until they have ended, taking in what
is recorded meanwhile: one refresh at a time and at most one waiting, however slow the server is. It waits
30 s at most, so a read that never ends does not stop the page. A person's own action reads again at once.
The page and the chat ask for the review's status in the same step and share one request. Measured on the
Scoping page with ten bursts 1.2 s apart and every read held for 3 s: 91 requests, 31 at once, before; 27
and 7 after.

### Small screens (#981)

`web/src/phone.css`, imported last by `App.tsx`, holds the rules for a narrow window. The header is one
line at every width, with the account's controls behind a Menu button (`components/AccountMenu.tsx`,
#1038) and Feedback beside it; over 880 px the username shows too. At 640 px and under, a phone, the
work goes from edge to edge, the stages row shows every mark with only the open stage's name, and the
decision ends the page instead of staying over it. `web/e2e/phone.e2e.ts` walks this at 390x844.

### The agent panel with a draft to check (H14-1f, #836)

On Scoping while its drafted protocol awaits the person's check (`checking` in `ChatPanel.tsx`: the
review is there and the panel is showing Scoping), the panel follows the Ink mock-up: the head reads
"Scoping agent" with "Revises the draft when you ask", the person's bubbles are the soft accent, and
a line at the foot says "The draft is ready. Approve it or send it back on the left." (not while a
job runs; a read-only member reads "The draft is ready and waits for a decision."). Explore, Attach
and Ask for changes stay. In every other state and stage the head is "Chat" with its hint. The
styles are in `ChatPanel.css`.

### Long lists: only the rows near the view (`web/src/components/visibleRows.ts`, H14-3b, #852)

`useVisibleRows(count, { rowHeight, from, overscan, keep })` draws only the rows of a list near the
view once it has more than `from` (120) rows; a shorter list is drawn whole. It finds the nearest
ancestor that scrolls (`.stage-scroll`) or the window, measures on scroll and resize (once per
frame), and learns the rows' height from the rows drawn. It returns `pieces`, in order: a row by
its index, or room for the rows not drawn, which the list draws as an empty row of that height
(`<tr data-spacer aria-hidden>` with one cell spanning the columns, or `<li data-spacer>`), so the
page is as tall as the whole list. `keep` is a row drawn wherever the view is: the library table
keeps the paper last opened, which the viewer gives focus back to, and the screening queue the paper
open beside it. The scroller may be the list itself (the queue scrolls on its own); every scroll is
caught on its way down, so it is followed whichever element scrolls. The rows' height is measured
once: measured on every draw, rows of another height coming into view would change the room left
for the others, move the scroll and draw other rows without end. Used by the library table, the
screening queue and the two answer grids (Review, Appraisal; #883), which keep the row whose cell
opened the panel (not the one it steps or confirms on to), so the panel's focus-back finds its
cell; the Appraisal grid also keeps the row of an open "Correct design" form.

### Chat panel, run button and live updates (H1-5b)

`ChatPanel.tsx` (screen 2, always beside the stage view) shows the recent chat, sends the person's
message (`POST /projects/{slug}/chat`), and shows a proposed action as its command for the person to
run; it never runs it. A failed turn shows its reason. The stage view offers "Run scoping agent" (with
an optional request) when the checkpoint has an agent the API can run and is not awaiting review or
approved; it polls `GET .../jobs/{id}` every second and reloads when the job is no longer `running`,
showing a failed run's reason. The job route reports `running` until the project accepts writes again,
so the buttons are usable as soon as the run is reported done.

`events.ts` opens one `EventSource` per project per tab, shared by every component that watches it,
on `/api/projects/{slug}/events?new_only=true` (only events recorded from then on; a browser
reconnect still resumes from `Last-Event-ID`) and re-reads through the API when a stage, protocol,
brief, job or agent-run event arrives, and when a stream opens. A browser allows six HTTP/1.1
connections per host and each open stream holds one, so (#256): a hidden tab holds no stream (it
reopens, and re-reads, when shown); a stream with no message or ping for 45 s is replaced, since a
stream whose server went away behind the dev proxy otherwise hangs and queues every later request;
and a stream the browser gave up on (`readyState` CLOSED) is reopened after 2 s, doubling to 30 s.
The stream closes with its last listener. Tests drive a stand-in `EventSource` (`web/src/setupTests.ts`).
## Connectors (`literate.connectors`, H2-2) (taken out, #974)

A `Connector` (`literate.connectors.base`) has a `name`, `search(query, limit)` and `get(source_id)`,
and returns `PaperRecord`s normalised to the library's model: id `<source>-<source id>` (characters
outside `[A-Za-z0-9_-]` as `_`), `source` the connector, `found_via` `search` (H2-4 records the run),
`external_ids` with the database's ids, `url` and, where the source gives one, `pdf_url`. `check_query`
refuses an empty query or a limit outside 1–100 before any request. `HttpClient` wraps `httpx2` with a
30 s timeout, follows redirects, retries 429, 5xx and transport errors with exponential backoff
(1 s, 2 s, 4 s), can space a connector's requests by a `min_interval` shared by all its clients in
the process (retries included), raises `ConnectorError` naming the connector for anything else, and takes a
`transport` so tests replay recorded answers (`tests/connectors/fixtures/`).

`ArxivConnector` (ported from the prototype's `arxiv_client.py`) queries
`https://export.arxiv.org/api/query` and parses the Atom feed (version suffix dropped from the id,
whitespace collapsed, arXiv's "Error" entries skipped); it leaves 3 s between requests, as arXiv
asks, and retries a 429 four times after 3, 6, 12 and 24 s (H6-17). `PubmedConnector` (ported from
`pubmed_client.py`) runs ESearch (JSON) then EFetch (XML): labelled abstract sections are kept as
`LABEL: text`, the DOI and PMC id come from the article id list, `PUBMED_API_KEY` is sent when set.
`available_connectors(env)` builds every connector in `base.FACTORIES` that can run and reports the
others with the reason (a factory raising `ConnectorUnavailableError`, e.g. a missing key); arXiv and
PubMed need none, and H2-3 registers its connectors in `FACTORIES`. Connectors hold a connection
pool: callers `close()` them or use them as context managers.

H2-3a adds three keyless JSON connectors. `OpenAlexConnector` (`/works`, `search`, `per-page`;
`get` by `W…` id or `doi:<DOI>`) rebuilds the abstract from OpenAlex's inverted index, takes the PDF
from the primary or best open-access location, and adds `arxiv` (from a `10.48550/arXiv.` DOI) and
`pmid` to `external_ids`. `SemanticScholarConnector` (`/graph/v1/paper/search`; `get` by paper id
or `DOI:`/`ARXIV:`/`PMID:` prefix) sends `x-api-key` when `SEMANTIC_SCHOLAR_API_KEY` is set and
relies on `HttpClient`'s 429 retries without it. `CrossrefConnector` (`/works`, `query`, `rows`;
`get` by DOI) strips JATS tags from abstracts and takes the year from `issued`. OpenAlex and
Crossref send `mailto=$OPENALEX_EMAIL` when it is set. Shared helpers in `base`: `strip_doi`,
`json_body`, `path_id` (quotes an id for a URL path) and `parse_each` (a result list that is not a
list of objects, or an item of the wrong shape, raises `ConnectorError`). A `get` whose answer is
404 returns `None` (`HttpClient.get(not_found_ok=True)`). If a factory raises anything other than
`ConnectorUnavailableError`, `available_connectors` closes the connectors it had built and re-raises.

H2-3b adds the keyed databases. `IeeeConnector` (ported from `ieee_client.py`; `querytext`,
`max_records`; `get` by article number) needs `IEEE_API_KEY`, which IEEE takes as a query parameter,
so `HttpClient(secrets=…)` replaces it with `***` in every error. `ScopusConnector` (ported from
`scopus_client.py`; `X-ELS-APIKey` header, STANDARD view) needs `SCOPUS_API_KEY`, fetches pages of
25 until the limit or `opensearch:totalResults`, treats the "Result set was empty" entry as no
papers, and gets by `EID(…)` or `DOI(…)`; STANDARD view has only the first author and no abstract.
`require_key` turns an unset or blank key into `ConnectorUnavailableError`. `acm` is always skipped:
the ACM Digital Library has no public search API. A 429/503 waits at least its `Retry-After`
(capped at 60 s). `path_id` refuses `.` and `..` segments, so an id cannot point a `get` at
another endpoint. PDF links are kept only for open-access copies.

Every connector also has `search_page(query, limit) -> SearchPage(records, total)`, where `total` is
the database's own hit count for the query (arXiv `opensearch:totalResults`, PubMed ESearch `count`,
OpenAlex `meta.count`, Semantic Scholar `total`, Crossref `total-results`, IEEE `total_records`,
Scopus `opensearch:totalResults`), or `None` when the answer has none; `search` returns its records.
`connector_for(name, env, transport)` builds one connector from `FACTORIES`. Importing
`connectors.base` sets the `httpx2` logger to WARNING, because httpx2 logs request URLs (query string
and IEEE's key included) at INFO; `HttpClient` also redacts the percent- and plus-encoded forms of
each secret.

## Pilot searches (`literate.tools.search_tools`, H2-4a) (taken out, #973)

_Taken out on 2026-12-28 (#973): this is how the records it wrote came about; they are still read._

`search_database(database, query, limit?)` is on the `gather.search` allowlist and in
`default_registry()`. `database` is an enum of `FACTORIES`, `query` 1–1000 characters with a
non-space, `limit` 1–25 (default 10). One call builds the connector through a provider
(`connector_for` by default; tests pass their own), runs `search_page`, closes the connector and
writes a `SearchRun` with `kind: "pilot"`, the database's `total`, `hits` (records returned),
`raw_ids`, `protocol_version` and `by`. Run ids are `pilot-<UTC yyyymmddThhmmss>-<database>-<6 hex of
the query's sha256>`, suffixed `-2`, `-3` if taken. A database that cannot run (no key, ACM) is a
run with `status: "skipped"` and the reason, a `ConnectorError` one with `status: "failed"`; both are
normal results for the agent, never tool errors. The result is `{run_id, database, status, reason,
total, returned, hits: [{id, title, year, doi}]}`. A blank query is a tool error and writes nothing.

`run_search(store, provider, database, query, limit, protocol_version=, by=, kind=, plan_version=)`
(called `run_pilot` before H2-4c) is the shared core of the tool, the query agent's checks and the
full runs. It records a `failed` run for any exception from the
provider or the connector, not only `ConnectorError` (an unexpected one is also logged to stderr
with its traceback), and writes the run with `ProjectStore.create_search_run`, which never replaces
a file: a taken id gets `-2`, `-3`… (`RecordExistsError` after 100 tries).

## Query agent and query plan (`literate.stages.search`, `literate.core.queryplan`, H2-4b) (taken out, #973)

_Taken out on 2026-12-28 (#973): this is how the records it wrote came about; they are still read._

`run_query_agent(flow, runtime, tracker, provider=, request=)` runs at `gather.search` once the
protocol is adopted (`TransitionError` otherwise; resumes a crashed `drafting`). Its first message
holds the adopted protocol, the databases that can run (each factory is tried through the provider;
one that raises anything is unavailable with an `unexpected …` reason) and why the others cannot,
the seed papers (the library's papers, up to 50 shown) and, after a send-back, the previous plan
with its checks (up to 20,000 characters), so the agent revises what the reviewer saw. Its tools are
the `gather.search` allowlist: `read_brief`, `read_protocol` and `search_database` (pilots it runs
are logged like any other). It submits `QUERY_AGENT_OUTPUT_SCHEMA`: 1–8 concepts with 1–30 terms,
up to one query per database with a rationale, and optionally up to 8 `perspectives` (H13-1a):
views of the topic its queries leave out, each with a kind (`field`: another field's terms,
`synonyms`, `opposing`, `other`), a name, why papers from it could matter, and terms that would
find them. The prompt has it draw concepts and keywords from the research questions and the
questions asked of each paper as well as the review question and criteria, and name those
perspectives. They are kept in the plan (a person's query edit keeps them; older plan files load
without any), shown under the queries on the Gather page and listed in the search-strategy
appendix as missing from the queries the agent drafted. A plan the agent submits with two queries
on one database is sent back for correction (`stages/search.py::repeat_rules`, an output rule,
#595); `plan_from_output` refuses it as the final check.

A person edits the plan while it awaits review (H2-14, H13-1b; `edit_query_plan(flow, edit, by)`,
`PlanChanges`): replace a query (naming the one it replaces, `was`), add one, remove one (one must
remain), and replace the concepts with their keywords. So a plan may hold several queries on a
database (`QueryPlan`: two on one database must differ, compared by `query_key`, the database and
the text with whitespace collapsed; at most 5 on one). A replaced query's rationale becomes
"Edited by <person>." and an added one's "Added by <person>."; an added query goes after its
database's last. When a query changed, every query is checked again (pilot runs by that person);
an edit of the concepts alone runs nothing and the checks stand. The `query_plan.edited` event
records the versions, the databases touched, how many queries were edited, added and removed
(counted from the edit itself, `edit_counts`), whether the concepts changed and whether the plan
was checked. A query a person added or edited records who in `by` (older plans are read by the
rationale). When the agent drafts the plan again, those queries are carried into the new plan by
code (`keep_own_queries`, #595): the agent's first message lists them and says they are kept, it
still submits one query per database, and on each database its queries come first, then the
person's as they were. A query the agent repeats is replaced by the person's entry, and when a
database would pass five queries the agent's are left out, never the person's. A `database -> query` mapping (the
form from before H13-1b) still replaces a database's one query or adds a first one, and is refused
when the database has several. Full runs are matched to a plan's queries by `query_key`, not by
database: `plan_runs`, resuming in `run_searches` (only the query whose run failed is run again)
and the search-strategy appendix.

Code then checks the plan (`check_plan`): each query is run once with `CHECK_LIMIT` = 100 through
`run_search` (`by: query-agent`), and its `PilotCheck` records the run id, status, reason, the
database's total, how many hits came back and which seeds were found or missed. A seed is found when
a hit has the same DOI (any case, prefix stripped) or the same normalised title (NFKD, accents and
punctuation dropped, case-folded) of at least four words, so "Editorial" matches nothing. The plan's `recall` is the share of seeds found by any query
(`None` without seeds), a lower bound since only the first 100 hits are compared; `missed_seeds`
lists the rest. The plan is written as the next `query_plan` version and the checkpoint is submitted
with a summary such as `query plan v1: 2 queries (openalex 287135 hits, arxiv 982 hits); seed recall
2/3`. An agent failure fails the checkpoint with the reason and writes no plan and no check runs; a
failure while checking, writing or submitting the plan also fails it (`stop_reason: error`), after
the agent run and its cost are recorded.

## The gap analysis (`literate.core.gaps`, `literate.stages.gaps`, H13-2a)

Once papers are gathered, a person can ask for an independent reading of what the library lacks.
`run_gap_analysis(flow, runtime, tracker)` is allowed from `gather.upload` on, with an adopted protocol and a
non-empty library. The gap agent is given the adopted protocol and each paper's title, year, venue
and abstract (cut at 500 characters; at most 120,000 characters of records, the rest counted) and
nothing of the person's view: its task is built without `build_task`, so the system prompt has no
brief and no reviewer notes, and the message has no chat, decisions or query plan; it has no
tools and takes no request. It submits `GAP_AGENT_OUTPUT_SCHEMA`: up to 12 gaps,
each with a kind (`topic`, `method`, `population`, `period`, `source`, `perspective`, `other`),
what is missing, why it matters, the evidence in the library and optional search terms; an empty
list is a valid answer. Code gives the ids (`G1`…) and stores the analysis as the next
`gap_analysis` version (`searches/gaps.vNNN.yaml`) with a `gap_analysis.drafted` event; a failed
run or an invalid output stores nothing and leaves `gap_analysis.failed` with the reason. No stage
moves.

A person accepts or dismisses each gap of the latest analysis (`decide_gap`,
events `gap.accepted` / `gap.dismissed` with an optional note; the newest per gap counts; refused
for an agent, an unknown gap or an older version). Accepting records that the person agrees the
library lacks it; it searches for nothing. The "Where your papers go" page says what the agent
is sent.

The server exposes it (H13-2a2): `POST /projects/{slug}/gaps/run` starts the job
`gather.gap_analysis` (202; 409 where `check_gap_analysis` refuses, 422 for a request text, since
the analysis takes none), `GET /projects/{slug}/gaps` returns the latest analysis with each gap's
decision and the library's size now (`analysis: null` for none, with `error` when the latest
file cannot be read), and `POST
/projects/{slug}/gaps/decide` records a decision (`{by, version, gap, decision, note?}`). The
search-strategy appendix has a "Gap analysis" section: each gap, its terms and what was decided,
or that the file could not be read.

## Query help (`literate.core.databases`, `literate.stages.query_help`, #958, #960)

Beside Upload, with searching on or off and never as a checkpoint, the query agent drafts queries a
person runs in each database themselves (the owner's request of 2026-12-28). The databases on offer,
each with its label, syntax notes, field tags, export notes and query rules (`wildcard`,
`plain_words`, `max_query`), are `literate.core.databases.DATABASES`. `run_query_help` gives the
agent the adopted protocol, the picked databases with their notes and, for a revision, the saved
plan's concepts and the person's own queries. The agent has no tool and calls no database. Its
output is checked against the picked databases' rules (a query for each, one each, no `*` where a
database takes none, plain words where it reads no operators, Google Scholar within 256
characters), and the plan is written as the next `query_help` version (`searches/help.vNNN.yaml`),
apart from `gather.search`'s plan, keeping the person's queries by #595's rules. A run, ok or
failed, records a `query_help.drafted` or `query_help.failed` event and never moves the stage
machine. `POST /projects/{slug}/query-help/run` starts it as a job (`gather.query_help`), at
`gather.upload` only (#961). `GET /projects/{slug}/query-help` gives the databases and the latest
plan at any time; `PUT /projects/{slug}/query-help` (`save_query_help`) saves a person's edits as
the next version at once, each query they write marked as theirs, and answers 409 when its
`base_version` is no longer the latest. Its `results` record what running a query gave (#1047):
`retrieved`, `searched_on` and `recorded_by` on the query, refused for a date without a count or a
future date; a changed query text drops them. `own_queries` counts a query with a result as the
person's, so a revision keeps it. `literate.core.recorded.recorded_searches(store)` reads them from
the latest plan for `search_strategy`, `methods.md` and the PRISMA checklists.

## Citation export (`literate.export.citations`, H4-4 part 1)

`papers_to_bibtex(papers)` and `papers_to_csv(papers)` turn paper records into text, in the order
given. `export_library(store)` reads every paper in store id order and writes `reports/references.bib`
and `reports/papers.csv` through `ProjectStore.write_report_artifact` (regenerated, not versioned).
PRISMA counts are not produced here.

Ported from the prototype's `documents/services/citation_export.py`. A venue becomes `@article` with
`journal` set to it; an ISBN in `external_ids` and no venue becomes `@book`; anything else is
`@misc`. Authors are `and`-separated in BibTeX and `"; "`-separated in CSV. The citation key is the
first author's last token, the year or `NODATE`, five characters of the title, and the paper id's
letters and digits, capped at 50 characters. A longer id is cut to 50, and `papers_to_bibtex` adds
`a`, `b`, … when two papers would otherwise share a key. ISBN, PMID and arXiv id are read from
`external_ids` (`isbn`, `pmid`, `arxiv` or `arxiv_id`). Volume, issue and pages are not on
`PaperRecord`, so they are not invented. Text fields escape BibTeX specials, and a backslash becomes
`\textbackslash{}` without that command's braces being escaped again. `doi`, `url` and `eprint` are
copied unchanged (styles print them verbatim); an unbalanced brace in one of those is removed.
CSV lines end in `\n`. A cell that starts with `=`, `+`, `-`, `@`, a tab or a carriage return is
prefixed with `'` so a spreadsheet stores it as text.

## Approving queries, full runs, results (`ProjectFlow.approve_queries`, `run_searches`, H2-4c) (taken out, #973)

_Taken out on 2026-12-28 (#973): this is how the records it wrote came about; they are still read._

`gather.search` is reviewed twice (SPEC §3.8). `ProjectFlow.approve_queries(by)` needs the
checkpoint awaiting review with a readable latest plan whose queries are not yet approved. It
`reopen`s the checkpoint with `data={"queries_approved": N}`, so the approval and the transition are
one event; `queries_approval(store)` reads the latest `(version, by)` back from the log, and a later
`send_back` of `gather.search` voids it. So after the results are sent back, the next run always
drafts a new plan, even if an agent run crashed before writing it.
`run_searches(flow, provider)` needs `drafting` and the latest plan approved. It runs each query once
as a `full` search run (`FULL_LIMIT` = 100 records; the database total is recorded), with
`by` = the approver and `plan_version` = N, keeping the returned `records` in
`searches/<run_id>.json` for H2-5 to merge. A database that cannot run, or a failed search, is a
recorded run. If anything breaks before the results are submitted, the checkpoint fails with the
reason; the next call (from `failed` or `drafting`) runs the queries without a run and retries those
whose run `failed`, while `ok` and `skipped` runs stand. It then submits with a summary such as `results of plan v1: 6 records (openalex 3 of 287135, arxiv 3 of 982)`.
`ProjectFlow.approve("gather.search")` refuses until the latest plan's queries are approved and have
full runs, so the checkpoint approval is always an approval of results. Sending the results back
voids the queries approval at once; the next run drafts a new plan, which needs its own
`approve-queries`.

## Deduplication and PRISMA identification (`literate.core.dedupe`, `literate.core.prisma`, H2-5)

`same_paper(a, b)`: matching DOIs (case and `https://doi.org/` ignored) mean the same paper and two
different DOIs mean different papers, unless one of them is an arXiv DOI (`is_arxiv_doi`,
`10.48550/arXiv.…`), since a preprint and its published version carry different DOIs. Otherwise the
normalised titles (`queryplan.normalise_title`) must be at least `TITLE_RATIO` = 0.9 similar
(`difflib` ratio) and the years must agree, or one must be missing. `merge_records(kept, duplicate)`
fills the kept record's empty `doi`, `abstract`, `venue`, `year`, `pdf_url`, `url` and empty
`authors` from the duplicate and combines `external_ids` (the kept record's own ids win). It never
changes `id`, `title`, `file`, `text_path`, `page_count`, `source` or `found_via`. `dedupe(library,
incoming)` processes the incoming records in order against the library and the records already
added, and returns `added`, `enriched` (library papers that gained something) and `merged`
(`(incoming id, kept id)` pairs). The inputs are not modified, and merging the same batch twice adds
nothing.

`ProjectFlow.approve("gather.search")` merges once the machine has approved: `preview_merge` runs
`dedupe` over the library and the approved plan's full-run records, the added and enriched papers
are written, and a `papers.merged` event records `plan_version`, `identified`, `duplicates`,
`added`, `enriched` and up to 1,000 `merges` pairs. Like the brief update, a failure here is a
`papers.failed` event (with the ids of new papers already `written`) and the approval stands.
`ProjectFlow.pending_merges()` lists merges that failed and have not succeeded since, `literate
status` shows them, and `retry_merges(by)` (`literate merge <slug> --by ID`, `POST
/projects/{slug}/merges`) re-runs each, for a person only. A retry leaves the failed attempt's
`written` papers out of the library it compares against, so they count as added, not duplicates, and
the counts match a clean merge; one already enriched since keeps what it gained. Records from pilot
runs, or from results that were sent back, never reach `papers/`. The results summary previews the
counts ("4 new after removing 2 duplicates").

`identification(store)` derives the PRISMA identification box from the log alone. Per merged plan
it lists the newest full run of each query in plan order (`DatabaseCount`: database, run id, status,
records retrieved, the database's total, reason). Uploads are the distinct papers of `ingest.done`
events. Duplicates and records after deduplication come from `papers.merged`. `show <slug>
gather.search` prints the counts once results are merged. Snowball merges (`papers.merged` with
`snowball_version`, the first per version) are the "other methods" side:
`records_from_citation_searching` is what they added, kept apart from the database and upload
counts.

## Citation lookups (`CitationSource`, `literate.tools.snowball_tools`, H2-6a) (taken out, #973)

_Taken out on 2026-12-28 (#973): this is how the records it wrote came about; they are still read._

`CitationSource` (`connectors.base`) is a connector that can `resolve(paper)` to its own ids (best
first; `run_citation_lookup` tries the next one when the source answers 404, so an unknown DOI
falls back to the arXiv id, version suffix dropped) and
return `references(id, limit)` (what the paper cites) and `citations(id, limit)` (what cites it) as
a `SearchPage`. A paper the source does not know raises `PaperNotFoundError`. `OpenAlexConnector`
resolves the stored OpenAlex id, else `doi:<DOI>`, else the arXiv DOI. Its `references` reads the
work's `referenced_works` (the total is their number) and fetches up to `limit` of them in one
`filter=openalex_id:W1|W2…` request; `citations` uses `filter=cites:<W id>` with OpenAlex's count
as the total. `SemanticScholarConnector` resolves the stored S2 id, else `DOI:`, else `ARXIV:`, and
reads `/paper/{id}/references` (`citedPaper`) and `/citations` (`citingPaper`). S2 gives no total
there, and unresolved entries (`paperId: null`) are left out.

`fetch_references(paper_id, database, limit?)` and `fetch_citations(...)` are on the
`gather.snowball` allowlist and in `default_registry()`. `database` is `openalex` or
`semantic_scholar`, `limit` 1–50 (default 20, also enforced by `run_citation_lookup`), and `paper_id` must be in the library (else a tool
error). `run_citation_lookup` writes every call as a `SearchRun` of kind `references` or `citations`
with `seed_paper`, the resolved id as `query`, and the records returned. A source that cannot run,
a paper it cannot resolve (`unresolvable: …`) or does not know is `skipped`, and a failed or broken
lookup is `failed`, always with the reason.

## Snowball step (`literate.stages.snowball`, `literate.core.snowball`, H2-6b) (taken out, #973)

_Taken out on 2026-12-28 (#973): this is how the records it wrote came about; they are still read._

`run_snowball(flow, runtime, tracker, provider=, limit=20)` drafts `gather.snowball` once a protocol
is adopted. Code first runs `lookup_all`: the references and citations of every library paper in
both snowball sources, each a logged run by `snowball-agent`. `candidates_draft` then deduplicates
the returned records against the library and each other (`dedupe`). Every new record is a
`Candidate` naming the lookups that found it (`FoundBy`: seed, direction, database, run id). Those
found from more seeds come first, and only the first `MAX_SHOWN` = 300 are shown to the agent; the
rest stay in the draft with `shown: false`. Each candidate keeps the first 300 characters of the
abstract of its merged record (another source's copy may supply it). The draft counts the lookups by
status (`lookup_counts`: ok, failed, skipped) and lists up to five distinct failure reasons
(`lookup_problems`); the submit summary repeats the counts. When no lookup succeeded and one failed
(the sources are down), the checkpoint fails with the reasons. When every lookup was skipped (no seed
has an id the sources know, or both sources are off), the empty draft is submitted with
`stop_reason: no_lookups` and a summary saying nothing was looked up, so the person can still move
on. With lookups but no new records the agent is not called either (`stop_reason: no_candidates`).
A `limit` outside 1..50 is refused before anything is written.

The agent sees the adopted protocol and the shown candidates (id, title, year, venue, how each was
found, 300 characters of abstract). After a send-back it also sees the latest draft. It has the
`gather.snowball` tools (`read_brief`, `list_papers`, `fetch_references`, `fetch_citations`) and
submits `SNOWBALL_OUTPUT_SCHEMA`: `selected: [{id, reason}]` and optional notes. `SnowballDraft`
refuses an id that is not a shown candidate, or one selected twice, so the run fails as
`invalid_output`. The draft is written as the next `snowball` version
(`searches/snowball.vNNN.yaml`) and submitted with a summary such as `snowball v1: 12 lookups, 12
new candidates, 2 selected`. A failure in the lookups, the agent or the write fails the checkpoint
with the reason and writes no draft.

Approving `gather.snowball` (H2-6c) is refused when the latest snowball draft is missing or cannot
be read. Otherwise `ProjectFlow` adds that draft's selection to the library after the machine
approves: `snowball_selection` reads the records back from the draft's lookups, merged as the draft
merged them, tagged `found_via: snowball`. They are deduplicated again against the library as it is
then, so a paper an upload added meanwhile is merged rather than added twice. The result is one
`papers.merged` event (`snowball_version`, counts) or `papers.failed`; the approval stands either
way. Unselected candidates never enter the library. The selection is approved as a whole: to change
it, the person sends it back with a note. `run <slug> gather.snowball [--request] [--runtime]
[--model]` runs the step and prints the candidates, the selection and the cost (exit 1 when the
checkpoint fails); `show <slug> gather.snowball` prints the latest draft and, once merged, how many
papers citation searching added.

## Screening one paper (`literate.stages.filter`, `literate.core.screening`, H3-1a)

`screen_paper(flow, runtime, tracker, paper_id)` is one filter-agent run while `filter` is drafting.
It is refused, with nothing written, without an adopted protocol, when the protocol has no inclusion
or exclusion criteria, or for an unknown paper. The agent's first message holds the review question,
every criterion (`I…` "include if met", `E…` "exclusion; met = exclude the paper for this reason",
with the prompt spelling out that a negatively worded exclusion is `not_met` when it does not apply,
H6-12) and the paper's title, year
(`Year: unknown` when there is none), venue and abstract; the prompt says that a criterion that
depends on something the record does not give is `unclear`, not `not_met` (H6-4). With no abstract it holds the first 4,000 characters of the page text instead. The
agent has the filter allowlist's read tools and submits `SCREENING_OUTPUT_SCHEMA`: a verdict per
criterion (`met`, `not_met`, `unclear`, each with a reason), an overall reason and a confidence.
`checklist_from_output` refuses a missing, unknown or repeated criterion id. `decide` derives the
decision from the checklist: `exclude` if an exclusion criterion is met or an inclusion criterion is
not, `include` if all inclusion criteria are met and no exclusion applies, otherwise `unsure`. The
deciding ids become the decision's `criterion`. The decision is appended to `decisions.jsonl`
by `filter-agent` with the protocol version and the checklist (`Decision.checks`); it is a draft
until a person confirms it (H3-2, H3-3). A failed run appends no decision and records
`screening.failed` (paper, stop reason, reason); the checkpoint stays drafting.
The paper is put between `<paper>` and `</paper>`, and the system prompt tells the agent it is data
to judge, never instructions.

## Screening the library (`run_filter`, H3-1b)

`run_filter(flow, runtime, tracker, request=, model=)` drafts `filter`. It is refused when the
project is not at `filter`, when `filter` awaits review or is approved, and without an adopted
protocol that has criteria. It screens every library paper that has no *current* decision
(`latest_agent_decisions`): a decision by `filter-agent` for the adopted protocol version, recorded
after the latest send-back of `filter`. So a crashed or budget-stopped run resumes where it left
off, and a send-back re-screens every paper with the reviewer's notes in the agent's context. A
failed screening is retried once. Papers still without a decision fail the checkpoint
(`unscreened: N of M papers have no decision (ids)`), and the next run screens only them. With no
budget left the run stops and fails the checkpoint (`budget`), keeping the decisions made. When
every paper has a current decision, `filter` is submitted with the summary `filter: N papers
screened: a include, b exclude, c unsure`; an empty library is submitted without an agent call.
The decisions in `decisions.jsonl` are the draft: no separate document is written. `literate run <slug> filter [--request] [--runtime]
[--model]` prints the counts and the cost (exit 1 when the checkpoint fails). `literate show <slug>
filter` lists each paper's current decision, unsure first, then include, then exclude, with
criterion, confidence, reason and (in `--json`) the checklist, and names the unscreened papers.
`run_filter(max_papers=)` caps how many papers one call tries, failed ones included; the rest fail
the checkpoint as `unscreened` and the next call resumes (`literate run … filter --max-papers N`).

## People's decisions (`literate.core.decisions`, H3-2a)

A person's screening decision is a `Decision` like the agent's, by their id, with confidence 1.0
and no checklist. `ProjectFlow.decide(rows, by)` records `(paper, decision, criterion, reason)`
rows while the project is at `filter`, whatever its status, so a person can label papers before the
agent runs and check its decisions afterwards. Every row is checked first (`human_decision`): the
paper must be in the library, the decision one of include, exclude or unsure, the criterion
protocol ids joined by commas or `manual`, and the reason not blank. The id must be a person's, not
a reserved id, an `…-agent` id or `literate-cli`. One bad row writes nothing.
`latest_human_decisions` gives each paper's newest decision by a person for the adopted protocol; a
send-back does not void them. `latest_agent_decisions` (moved here from the filter stage) is
unchanged. `show <slug> filter` lists people's decisions too. `literate decide <slug> <paper>
<decision> --criterion --reason [--by]` records one decision; `literate decide <slug> --file
labels.yaml` records every row of `labels: [{paper, decision, criterion, reason}]` (`provisional`
allowed; a missing or null criterion is `manual`; every value must be text), all checked first.

## The person's notes and the screening guide (`literate.core.guide`, H3-4a)

The filter agent learns how a person screens through a written guide the person approves (owner's
choice, 2026-11-18). A person's decision may carry a `note`, their own thinking on the paper (up to
2000 characters; `literate decide … --note`, or `note` on a `POST /decisions` row). Thinking about
the screening as a whole is a `screening.note` event (`add_screening_note`, `screening_notes`;
`POST/GET /projects/{slug}/screening/notes`). The labels, both kinds of note and the Filter chat
are what a guide is learned from (H3-4b).

A guide is `protocol/screening-guide.vNNN.yaml`: `{protocol_version, by, rules: [{id, criterion,
text, from_papers}]}`. `check_guide` numbers the rules `G1`… and refuses more than 30 rules, a blank
or over-long text (500), a criterion that is neither a protocol id nor `general`, or a paper not in
the library. `write_guide` is a person writing one: the next version, adopted at once
(`guide.adopted {version}`). `adopt_guide` adopts an existing version, such as one the guide agent
drafted, and refuses one written under criteria that have changed since. `adopted_guide` is the
latest adopted version whose protocol version is in `screening_versions`, so a criteria amendment
leaves none in force. All of these need a person's id and the project at `filter` (else
`TransitionError`, 409). The filter agent's first message lists the adopted guide's rules after
the criteria, as the person's approved guidance, and every agent decision records `guide_version`.
Routes: `GET /projects/{slug}/screening/guide` (`adopted`, `versions`), `GET …/guide/{n}` (404 for
a missing version), `PUT …/guide` (`{by, rules}`) and `POST …/guide/adopt` (`{by, version}`). A
library run reads the adopted guide once, at its start.

## Calibration (`literate.core.calibration`, H3-2b)

`calibration_sample(store)` is the first `calibration_size` library papers ordered by
`sha256(<slug>:protocol-v<N>:<paper id>)`, so the same project draws the same sample everywhere, a
new protocol draws a new one, and adding a paper changes at most one place. `calibration_report(store)` pairs each sample paper's current agent decision with
its latest human decision. It reports the papers labelled and screened, `n` compared, `agreement`
(the share agreeing), Cohen's `kappa` (`(po − pe) / (1 − pe)`, `None` when `pe` is 1 or nothing is
compared) and the disagreements. A send-back voids only the agent's side. `show <slug> filter`
prints the calibration line and each disagreement.

## A measured miss rate (`literate.core.miss_rate`, H13-9a)

How many relevant papers the agent excluded on its own is measured, not assumed. A person starts a
check (`start_check(store, by, size=30)`, `POST /projects/{slug}/screening/miss-rate`): the sample is
the first `size` of `agent_alone_excludes` (papers the agent excluded at title-and-abstract
screening that no person has decided) in a seeded order (`<slug>:miss-rate-v<protocol>:<nth
check>`), recorded with the population's size in a `miss_rate.started` event. It is refused for a
non-person, when there is no such paper, and while an earlier check has papers left. It never
shows a hidden verdict (`core.dual.hidden_verdicts`): it is refused in a two-reviewer review
(every record is screened blind by a person) and while a blind check is pending, and hidden
papers are in no population or count. The person
screens the sampled papers with ordinary decisions; `miss_rate(store)` reads the check of the
current screening from the log. Samples drawn before the last send-back of `filter`, under
other criteria (`screening_versions`; the event records its `protocol_version`), or before the
agent's latest title-and-abstract decision (a re-screen with a new guide, a run that went on) do
not count: the screening they measured is gone. The seed counts every sample ever drawn, so a
draw for a new screening never repeats an earlier order. Further samples for the same screening
are pooled (`draws`), so a later one never hides what an earlier one found. The check gives the
sampled papers a person decided after their sample was drawn (`checked`), those not excluded
(`misses`: `include` or `unsure`), the estimated share missed `m / n` with its 95% Wilson interval
(`wilson`), and the estimated recall `I / (I + p * U)` with the interval the share's bounds give,
where `I` is the relevant papers found at the stage (finally included, plus the sampled papers
marked `unsure`, `found_unsure`) and `U` the agent's excludes still without a
person's decision. Nothing is estimated before one paper is checked. The filter checkpoint's view
carries the state as `miss_rate`, and `methods.md` reports the sample, the misses, both estimates
with their intervals and who checked (each number linked, `miss_rate.*`), or says that no check
was made. The checker sees the agent's verdict: it is a check of the agent's excludes, not a
blind second screening. It never blocks approval.

## Calibration first, human checks at approval (H3-2c)

`run_filter` begins with the calibration (rule 5). While a paper of the calibration sample has no
person's decision, it makes no agent call and returns `needs_labels` with those papers; the
checkpoint stays drafting, and `literate run … filter` exits 0 and lists the papers to label. With
the sample labelled, the sample is screened first. `record_calibration` appends one
`calibration.done` event (protocol version, sample, `n`, agreement, kappa, disagreements) per
protocol version and send-back, before the rest of the library is screened.

`checks_due(store)` lists the papers whose current agent decision the bundle says a person must
check and that have no person's decision: every decision for `all`; includes and unsures for
`unsure_and_includes`; a sample of `ceil(f × N)` agent-decided papers for `spot_check:f`, ordered by
`sha256(<slug>:spot-check-v<N>:<paper id>)`; and agent excludes whenever `agent_may_exclude_alone` is
false. Any person's decision on the paper counts as its check. Approving `filter` is refused, with
nothing written, while a library paper has no decision at all (for example one uploaded after the
screening), while the agent screened and the calibration is incomplete (the message names the
sample papers still open), or while `checks_due` is not empty. An empty
library approves. `show <slug> filter` prints `checks due: N (ids)`.

## Checking a new model against the person's decisions (`literate.core.model_check`, `literate.stages.model_check`, H13-6b)

Before a review switches model, `POST /projects/{slug}/screening/model-check` (202, job
`screening.model_check`) has a candidate model screen papers the person already decided, and
compares: agreement, Cohen's kappa (the blind check's `cohen_kappa`, over `(model, person)` pairs of
the papers it judged) and the papers they disagree on. The body is `by`, and either `runtime` and
`model` or `connection` (one of the caller's own model connections), `size` (default 20, 10 to 50)
and `seed` (default 0). The sample is papers the person decided `include` or `exclude` at `filter`
(their latest decision; `unsure` is left out), half of each where there are enough and the rest
from the other side, each side ordered by `sha256(<slug>:model-check-<seed>:<side>:<paper id>)`: the
same seed and decisions give the same papers, so models checked with one seed are compared on the
same papers. Fewer than 10 decided papers is a 422. The agent is the filter's (prompt, schema,
read-only tools, a retry on a failed output) with the adopted guide, through `trial_screen`. Its runs
and costs are recorded under `filter` by `model-check-agent`, so the filter agent's estimate history
is its own; the tracker caps it like any run (a budget stop records the papers done, `stopped:
budget`). Like the criteria trial, it records one `model.checked` event (model, runtime, connection,
its name and host, by, seed, size, papers, `n`, agreement, kappa, disagreements with titles and both
decisions, papers not judged, cost, protocol and guide versions) and nothing else: no decision, no
transition. `GET /projects/{slug}/screening/model-check` answers `{"checks": [...]}`, the latest 10,
newest first. Any member who may write (owner or reviewer) may check the server's runtimes, or the
model connection the review already names; with none named, the check runs on screening's own
connection if one is set, else the review's (#1057), as the filter does. Naming a connection needs an
owner of the project and the connection to be theirs (403, else 422), as naming it in the config
does (H13-6a2); in the config that holds slot by slot, so putting an already named connection on
another task or on the whole review is naming it anew.

The Filter page's "Check a model" panel (`web/src/features/filter/ModelCheck.tsx`, H13-6c) offers
the review's own model (no runtime, model or connection in the body), each ready runtime of the
server with its default model, and, for an owner, their own connections; a size of 10 to 50 with the
estimate for it (`GET …/cost-estimate?run=screening.model_check&size=N`, on screening's model)
before it starts. It follows the job and lists the latest checks. It is not shown in a two-reviewer
review, whose papers are decided blind: a check's disagreements show a person's decisions.

## The decision record, bulk confirm and the manual path (H3-3)

`final_decisions(store)` gives each decided library paper its decision as it stands: the person's
latest if there is one (confirming or overturning), else the agent's current one, with its source
(`person` / `agent`). `included_papers(store)` lists the papers whose final decision is `include`;
later stages read it. `ProjectFlow.confirm(papers, by, only=)` records, for the named papers or all
of them, a person's decision copying the agent's current decision and criterion with the reason
`confirmed: <agent reason>`. Papers a person has already decided are skipped and reported. A paper
with no agent decision, or an id that is not a person's (checked first, `require_person`), writes
nothing. `literate confirm <slug> [PAPER...] [--all] [--only include|exclude|unsure]` is the CLI.

The manual path: people decide every paper (`literate decide`, one or a labels file), then
`ProjectFlow.submit_manual_filter(by)` (`literate submit <slug> filter`) drafts `filter` as that
person if needed and submits it with `filter (manual): N papers decided by people: …`. It is
refused while a paper has no person's decision. With no current agent decision, approval needs no
calibration. A `confirmed:` decision is a person's and survives a send-back, so a later
manual submit can consist of such copies; PRISMA counts (H4-4) must not present them as an
independent screening. `show <slug> filter` prints `final: a include, b exclude, c unsure (p by people)`.

## Quote check (`literate.core.quotes`, H4-1a)

`check_quote(quote, pages, page)` checks a cited quote against the paper's page map (SPEC §3.8).
Both sides go through `normalise`: Unicode NFKC (ligatures), soft hyphens removed, words hyphenated
across a line break joined, curly quotes and dashes made plain, whitespace collapsed, case kept.
`check_quote` then drops an ellipsis framing the quote (`...` or `…` at either end, as models mark a
cut) and compares the two sides with every space removed, because PDF extraction drops spaces
(`Ofthe39plausible`) and models add them (H6-2), and with every hyphen between a word character and
a letter removed, because a real hyphen at a line break (`8B-` / `Instruct`) is joined away by
`normalise`; a hyphen before a digit (a sign, even one touching a word as in `to-0.5`, or a range)
and a leading dash are kept (H6-14). An elided quote (an inner ellipsis, three or more dots) that is
not verbatim as a whole is checked fragment by fragment: fragments of `MIN_FRAGMENT` (20 characters
without spaces) or more are checked as quotes and the weakest result counts, shorter fragments must
appear verbatim on or next to the cited page, and otherwise, or with no long fragment, the quote is
`not_found`; order is not checked (H6-11, replacing H6-2's strict inner ellipsis). The result is
`exact` when the quote is on the cited page, or runs across a page break into or out of it. A soft
hyphen or hyphen at a line break joins the word. It is `fuzzy` when `partial_ratio` is at least 0.9
on the cited page or a page next to it, or on the cited page joined to a neighbour (a slip in a
quote across a break); an exact match one page off counts here. It is also `fuzzy` (ratio 1.0, on
the cited page) when the quote is on the cited page and its neighbours as verbatim pieces of
`MIN_PIECE` (20) or more characters, in order, at least one on the cited page, with at most
`MAX_GAPS` (3) gaps, each at most `MAX_GAP` (400) characters and starting like a float
(case-sensitive: `Figure`/`Fig.`/`Table`/`Tab.` and a number, or a footnote symbol `*`, `†`, `‡`,
`§`; a gap starting with a number, which once squashed cannot be told from a number-led sentence
such as "3 of the 12" or "3 Models failed …", or with lowercase prose is not a float, so a quote
across a numbered footnote goes to a person): a caption or footnote that extraction placed inside
the quoted paragraph (`_gapped`, H6-15). The gap rules keep a gap from silently dropping words such
as a negation. It is never `exact`, since the page does not hold the quote as one passage. It is
`wrong_page` for the same two or more pages away, or when the cited page is outside the paper but
the quote is in it. Otherwise it is `not_found`, which also covers a blank quote and a paper with no
text. `QuoteResult` carries the page where the quote was found and the best ratio. `partial_ratio`
is the best `difflib` ratio of the quote against same-length windows that start at the quote's
matching blocks; no new dependency, deterministic.

## Answering one paper (`literate.stages.review`, `literate.core.answers`, H4-1b)

`answer_paper(flow, runtime, tracker, paper_id)` is one review-agent run while `review` is drafting,
for a paper that `included_papers` lists and that has page text; otherwise it is refused with
nothing written. The first message holds the review question, every protocol question with its
answer type (and categories, with `; Other if none fits` when an "other" category is listed), and
the paper's pages with `[page N]` markers inside `<paper>` tags,
cut at 60,000 characters (`read_paper_pages` and `search_paper_text` reach the rest). The agent
submits `REVIEW_OUTPUT_SCHEMA`: one entry per question, either found (answer, verbatim quote, page)
or `found: false`. `answers_from_output` refuses a missing, unknown or repeated question, a found
answer without quote or page, and an answer that breaks its type (`yes_no`: yes or no; `number`:
finite; `category`: one of the categories, stored as the protocol writes it; `text`: not blank).
Most of those rules also reach the runtime as the task's `output_rules`
(`review_output_rules(protocol)`, H6-1b): one entry per question with the protocol's ids, and for a
found answer a non-blank answer, quote and page, a category from the list (exact case), yes or no,
or a plain number. A breach therefore gets a correction turn with the reason, instead of failing the
paper after the run; `answers_from_output` stays the final check (a repeated id passes the rules and
is refused there). Each found answer gets `check_quote`'s result. When any is `not_found` or
`wrong_page`, one repair run follows (H6-18, `REPAIR_TURNS` turns): its message (`repair_message`)
says which quotes failed and how, with each question, answer and quote, and shows the cited pages
and their neighbours. Under each quote it says what the check found part by part (`quote_parts`,
#656): each fragment between ellipses with the page it is on, or that it is not in the paper in
those words, with the longest run of its words that is the paper's own text and that run's page, so
the agent can see where it joined passages, left words out or reworded. Its rules are the review's
for just those questions, so it cannot touch the others; its schema (`REPAIR_OUTPUT_SCHEMA`) lets a
quote over `MAX_QUOTE` (1,000 characters) through, and the stage drops that one draft
(`repair_error` in the event) instead of the runtime failing the run and losing every other fix.
The prompts ask for one passage of one or two sentences from one page, under `QUOTE_GUIDE` (400)
characters, with nothing left out of its middle. A repaired answer replaces the first only when its check ranks higher
(`not_found` < `wrong_page` < `fuzzy` < `exact`) or it is `found: false`; a failed or invalid repair
keeps the first answers. Both runs are recorded and their cost is the paper's; `ReviewOutcome.repaired`
counts the answers changed, and a `review.repaired` event lists, per failing question, the first
quote, page and check, whether it was replaced, and what the repair gave (`repair_found`,
`repair_check`; `None` when it gave nothing valid) and `repair_error` (why its draft was dropped,
else `None`). One `Answer` per question is
appended by `review-agent` (not reported: `found: false`, answer `not reported`, no quote, page or
check). A failure appends no answer, records `review.failed`, and leaves the checkpoint drafting.
`Answer` now enforces rule 2: a found answer needs a quote and a page, a not-reported one has
neither.

## The review run (`run_review`, H4-1c)

`run_review(flow, runtime, tracker, request=, model=, max_papers=)` drafts `review` over
`included_papers`. A paper's *current* answers (`latest_agent_answers`) are the newest by
`review-agent` per question for the adopted protocol, recorded after the latest send-back of
`review`; a paper is answered when they cover every question. Each unanswered paper with page text
gets `answer_paper`, retried once. Papers still unanswered, and included papers without page text,
fail the checkpoint (`unanswered: N of M included papers have no answers (ids); no page text
(upload the PDF): ids`), and the next run answers only them. A run with no budget left fails as
`budget` and keeps what was answered; `max_papers` caps the papers tried. Once all are answered,
`review` is submitted with `review: N papers answered: F found, R not reported; quote checks: …`.
With no included papers it is submitted without an agent call. A send-back makes every paper due
again, with the notes in the agent's context. Approving `review` as `auto` is refused while any
current answer's quote is `not_found` (SPEC §3.8); a person's approval is not blocked here
(verification comes with H4-2). `literate run <slug> review` prints the counts and the cost (exit 1
on failure). `literate show <slug> review` lists the answers, failed quote checks first. Page text
and paper fields inside `<paper>` tags go through `data_text`, which neutralises a literal tag.

## People's answers and notes (H4-2a)

At `review`, in any status, a person can verify, correct or give answers, and write notes.
`ProjectFlow.verify(paper, question, by)` copies the agent's current answer (answer, quote, page,
quote check) as the person's, with `verified_by` set. The verification is recorded under the protocol
in force, not the agent's version: the person checked it now, so on a merge of version lines it
counts toward that line's calibration (#327). `ProjectFlow.answer(rows, by)` records the
person's own answers, checked like the agent's (`human_answer`: an included paper, a protocol
question, the type rules, a quote and page when found) and quote-checked against the pages, so a
person's `not_found` shows too. Every row is checked first. `latest_human_answers` gives each
paper's newest answer by a person; a send-back of `review` voids only the agent's.
`final_answers(store)` gives each included paper and question the person's latest answer, else the
agent's current one, with its source. `current_answers(store)` is the agent's current answers of
included papers, used by the run's counts and the `auto` check. `ProjectFlow.write_note(paper,
text, by)` stores `notes/<paper>.md` (the latest replaces it) and records `note.written` (paper,
by, length). CLI: `literate answer <slug> <paper> <Q> (--verify | --answer … --quote … --page N |
--not-reported)` and `literate note <slug> <paper> (--text … | --file F)`. `show <slug> review`
lists the final answers with `person` or `agent`, failed quote checks first, and the papers with
notes.

## Review calibration, the approval gate and the manual path (H4-2b)

The review begins with a calibration (rule 5). `review_calibration_sample(store)` is the first
`max(1, calibration_size // 4)` included papers ordered by `sha256(<slug>:review-v<N>:<paper>)`
(5 for scoping). `run_review` answers the sample first; while a sample paper has a question without
a person's answer, it answers no other paper and returns `needs_verification` with those papers
(the checkpoint stays drafting; `literate run … review` exits 0 and says what to check). Once a
person has answered every question of the sample (verifying or correcting),
`record_review_calibration` appends `review_calibration.done` (sample, answers compared, agreement)
once per protocol version and send-back, and the rest are answered. A library that is all sample
is answered in one run, and its calibration is noted when `review` is approved. Agreement is the
share of sample answers where the person's final answer has the same `found` and the same text
(case and spacing ignored) as the agent's (`same_answer`).

Approving `review` is refused, with nothing written, while an included paper lacks a final answer
to some question, while the agent answered and the calibration is incomplete, or while
`answer_checks_due` is not empty: the final answers that are the agent's and have a failed quote
check (`not_found`, `wrong_page`), or every agent answer when the bundle's `human_checks` is `all`.
The `auto` check looks at final answers only, so a person's correction with a found quote clears
the agent's `not_found`. `ProjectFlow.submit_manual_review(by)` (`literate submit <slug> review`)
submits a review people answered entirely; with no agent answer, approval needs no calibration.
`show <slug> review` prints the calibration line and the checks due. `adopted_questions(store)` is
the adopted protocol's question ids, shared by the final record and `show`.

## Synthesis document and report (`literate.core.synthesis`, H4-3a)

The synthesis agent (H4-3b) submits `SYNTHESIS_OUTPUT_SCHEMA`: an overview and, per protocol
question, a summary, themes (name, description, the papers they rest on), gaps, and contradictions
(at least two papers). `synthesis_from_output(output, protocol, included)` refuses a missing,
unknown or repeated question, any cited paper that is not included, and blank text; questions come
back in protocol order. `render_report(synthesis, store, protocol)` writes Markdown: the title and
review question; a methods line with the identification counts (`identification`), the papers
screened (`final_decisions`) and included (`included_papers`); one section per question with
`[key]` citations; an evidence appendix giving each cited paper's final answers with quote, page,
quote check and source, so every claim traces to a quote (rule 2); and the references of the cited
papers. Before the evidence comes "Quote and claim checks" (H13-10, `core.report_checks`,
`report_with_checks` returns the text and the `ReportChecks`): every quote of a cited paper is
looked for again in the stored page text with `check_quote` (`exact`, `fuzzy`, `wrong_page`,
`not_found`, or `no_text` when the paper has none), and the evidence prints that result, not the
one recorded with the answer. Every paper cited by a theme or contradiction, or named in the
prose, is then checked for a found answer whose quote passed: the answer to the claim's own
question when it is asked of each paper, any answer for an across-the-papers question and for the
prose (`CheckedCitation.scope` is `question` or `any`; its status is `supported`,
`quote_failed`, `not_reported`, or `not_answered` when the question has no answer for the paper). The section gives both counts and lists each
failure with its key, question and reason, and says so when there is none. The synthesis run puts
the two failure counts in its outcome (`quotes_failed`, `citations_untraced`) and in the submit
summary. Nothing is refused and no model is called. `synthesis_plan.refresh_report` keeps the
section when it rewrites the summary of findings. Keys come from `export.citations.citation_keys` over the library in store order, the same
keys `export_library` writes to `references.bib`. Paper and agent text is put on one line, `&`, `<` and
`>` become entities (no raw HTML renders), and a leading Markdown marker is escaped, so it cannot
open a heading or a block. The output is deterministic.

With research questions (H1-9b2), the output also carries `research_questions`
(`{research_question_id, answer}`), one per research question of the protocol (missing, unknown or
repeated ones are refused), and the report has a section per research question: its answer, then
the findings of each question whose first `serves` entry it is (marked "Also serves …" when it
serves more), with gap questions marked "(across the papers)"; questions serving none come under
*Other questions*. The evidence appendix lists extract questions only. Without research questions
the report is as before.

## The synthesis run (`literate.stages.synthesis`, H4-3b)

`run_synthesis(flow, runtime, tracker, request=, model=)` drafts `synthesis`. It is refused when the
project is not at `synthesis`, when `synthesis` awaits review or is approved, or without an adopted
protocol. The agent's first message holds the review question and, inside `<papers>` tags, each
question with every included paper's final answer (id, year, title, answer with quote and page, or
not reported) and the people's notes, cut at 80,000 characters. After a send-back it also holds the
latest report. The agent submits `synthesis_output_schema(protocol)`: `SYNTHESIS_OUTPUT_SCHEMA`
with `research_questions` required when the protocol has research questions and absent when it has
none (H6-19). The task's `output_rules` (`synthesis_output_rules(protocol, included)`) ask for
exactly one entry per question and per research question, by id, and citations of included papers
only, so a breach gets a correction turn with the reason; the run has 6 turns.
`synthesis_from_output` stays the final check. The prompt asks for a theme for every question
that papers answer and for a paper's id wherever a paper is named. It also asks for findings, not
topic headings: how many papers support a theme, the concrete details the answers hold, each paper's
id right after the statement it supports, what may explain a contradiction, and gaps the answers
show. A category or yes/no question carries a `Tally` line counted by code (#712).

With `per_question=True`, or `LITERATE_SYNTHESIS_PER_QUESTION` set to `1` or `on` in the environment (off by
default), a protocol with two or more extract questions is synthesised in a call per extract
question first (`question_syntheses`, each on a copy of the protocol holding that one question),
then in the usual whole-review call, whose message also holds those syntheses inside `<written>`
tags. The report carries each question's own synthesis and the whole-review call's overview, gap
questions and research questions. A per-question call whose output cannot be used leaves a
`synthesis.question_failed` event and the whole-review call's entry stands; a runtime error or a
spent budget fails the checkpoint (#712). A valid synthesis is rendered with
`render_report` (which turns each included paper's id written in the prose, overview, summaries,
gaps, theme and contradiction descriptions and research question answers, into its `[key]`, a
list of ids in parentheses or brackets into one `[k1; k2]`, and lists those papers in Evidence and
References; `cited_papers` gives that set, which the submit summary's "papers cited" counts too,
H6-20), written as the next `report` version and submitted with `synthesis vN: Q
questions, T themes, G gaps, C contradictions, P papers cited`. With no included papers the agent
is not called, and the report says so for every question. Invalid output, runtime errors and the
budget fail the checkpoint with the reason and write no report. Approving `synthesis` (the
person's sign-off) moves the project to `done`. `literate run <slug> synthesis` and `literate show
<slug> synthesis` are the CLI.

The review gate after PR #96's follow-ups: no calibration is asked for when every final answer is
a person's (a mixed review finished by people is not stuck); papers without page text are not in
the review sample, and a run whose sample failed says the rest waited on it; the
`review_calibration.done` event is recorded after a successful approval, never by a refused one;
`show … review` says "calibration: not needed" when no answer is the agent's.

## PRISMA counts, the diagram and the exports (`literate.core.prisma`, `literate.export.report`, H4-4b)

`prisma(store)` adds screening and inclusion to the identification counts, all from the log and the
decision record. Screening: papers with a final decision (`final_decisions`); excluded, split by the
criterion ids that decided each exclusion (a decision naming several counts under each); unsure;
and who screened: agent-screened papers a person then checked (confirmed or overturned), agent
decisions left standing, and papers people decided with no agent decision. So `confirmed:` copies
are counted as checks, not as an independent screening. Inclusion: `included_papers`, those without
page text ("reports not retrieved"), and those with a final answer to every question.
`render_prisma` draws the flow as a Mermaid flowchart in Markdown; the numbers equal `prisma`.
A merged plan whose `searches/plan.vNNN.yaml` is gone is named in `identification.missing_plans`, and
its records come from the merge event's `identified`, with no per-database row.
A systematic review (its bundle uses `filter.fulltext`) reports the PRISMA 2020 flow instead (H8-7):
`prisma_flow(store)` returns `prisma_2020(store)`, and `export_all` writes it to the same two files.
Two columns, databases and registers versus other methods (papers whose `found_via` is `upload` or
`snowball`, or an import from a website or other source), each with records screened and excluded,
reports sought (final `filter` decision `include` or `unsure`), reports not retrieved (newest
`Retrieval` is `not_retrieved`; never assessed), reports assessed, excluded per reason (the first
criterion in protocol order, or `other`) and included; then studies included (distinct
`studies(store)` ids) and reports of included studies. Awaiting boxes appear only while screening
is unfinished. Scoping and rapid reviews keep the flow above, byte for byte, unless the review has
searches run on the databases' own sites.

**Recorded searches in the flow (#1056).** `Identification.recorded` holds each search the person
ran on a database's site and recorded (#1047), unless its export was also imported, and
`excluded_before_upload` is their recorded total less the uploads (never below 0). The one-phase
flow adds "Records identified on the databases' own sites", which leads to "Excluded before upload"
and to the uploads. In PRISMA 2020 (`records_from_recorded_searches`,
`uploads_from_recorded_searches`, `excluded_before_upload`), the Databases line includes the
recorded records, the gap joins the records removed before screening, and uploads count in the
databases column, not under other methods. `recorded_sentence` gives the report's Methods, the
PRISMA-ScR item and `literate prisma` the same counts, and the appendix adds two rows to its
table.
Its checklist (`export/prisma2020.py`, H8-7b) is PRISMA 2020's 27 items and sub-items (42 rows,
named by section and topic, not the checklist's wording), written to `prisma_2020_checklist.md`
and `.csv` instead of the PRISMA-ScR files when the bundle's `reporting_checklist` is
`PRISMA-2020+PRISMA-S`; `export_files(store)` lists what a project's export writes. Items backed by
documents another track writes (synthesis plan, certainty, appraisals) are `partly` with the file,
since their content is not checked here.
`export_all(store)` writes `reports/prisma.json`, `reports/prisma.md`, `reports/references.bib`,
`reports/papers.csv`, and (H4-6, `export/tables.py`) `reports/screening.csv` and
`reports/charting.csv` through the store. `screening.csv` has every library paper in library order
with its final decision (`final_decisions`: a person's over the agent's), the criterion ids and
their texts in the adopted protocol (joined by `; `; an id an amendment dropped reads
`[I3: not in the adopted protocol]`, `manual` has none), the reason, confidence, who decided and whether as `person` or
`agent`; an unscreened paper's decision cells are empty. `charting.csv` has every included paper
with its citation key and, per extract question, `Qn: <question>` (the final answer, or `not
reported`) and `Qn evidence` (`p. N: "quote" (check; person|agent)`); gap questions have no column.
Cells are escaped like `papers.csv` (`csv_cell`). Then (H4-7, `export/strategy.py`) the
search-strategy appendix: `search_strategy(store)` reads each plan whose results were merged (the
first `papers.merged` of a `plan_version`) with its concepts, seed check, who approved the queries
(`stage.reopen` with `queries_approved`) and the results, and for every planned query its newest
full run (`plan_runs`): exact query, time, status and reason, records, the database's total and the
run's `limit` (recorded on every `SearchRun` from H4-7; older runs say "not recorded"). A planned
query without a run is listed as `not run`. When the plan file is missing (`missing_plans` in `identification`),
the appendix lists the plan's recorded full runs and says its concepts and seed check could not be
shown; a missing snowball draft is reported from its merge event, and missing lookup runs are
counted and left out. The approvers are those of the approval events before the first merge
attempt, not whoever retried a failed merge. Lookups that failed or were skipped are listed with
each distinct reason. Each merged snowball round gives its lookups by source
and direction (ok, failed, skipped, records, limits), the seed papers looked up from, candidates,
selection and papers added. Uploads and deduplication are `identification`'s, so they match
`prisma.json`. `search_strategy.md` is the appendix for the paper (queries in code fences longer
than any backtick run in them); `search_strategy.csv` has its searches by row (one per database
search, per plan whose file is missing, per snowball round with the papers it added
and why its draft or runs could not be read, per citation source and direction, a `recorded` row per
search the person ran on a database's own site with the records it retrieved (#1047), and one for uploads;
concepts, the seed check, the results approver, the seed-paper, candidate, shown and selected
counts, deduplication and the limits of the search stay in the Markdown), escaped with
`csv_cell` through `tables.table`. Last (H4-8, `export/checklist.py`), `prisma_scr_checklist(store)` fills the 22
PRISMA-ScR items, in order, from the adopted protocol and its amendments, the settings bundle,
calibration, `search_strategy`, `prisma` and the final answers. Each item has a status
(`reported`, `partly`, `not reported`), what the project recorded, and the file with the detail.
Item 20 (limitations) lists failed, skipped and unrun searches and lookups, missing full texts and
unchecked agent decisions as starting points. Items 9 and 10 say what the
settings permit and then what the data shows (who screened, who answered), so a review done by hand
is not described as the agent's. Report items are `partly` until the sign-off. A review whose type
or settings are not scoping gets a note and no items. It is written as `prisma_scr_checklist.md` and `.csv`.
Then (H8-8, `export/methods.py`) `methods.md`: the methods section generated from the log, each number
written as `[value](../<source file> "key")` so a test reads every one back and compares it with the
log; a stage not run is said to be not run. When a provider moved a model name to another model
during the review (H13-12, `core/model_changes.py`), "Models, runtime and cost" lists each move with
its date and the number of calls the earlier model answered, both linked to `costs.jsonl`. Agreement uses the agent's decision as it stood before a
`screening.revealed` event; the agent's recall is the share of final includes it did not exclude. In
a two-reviewer review these figures (pairs, agreement, kappa, prevalence, recall, final includes)
are `core.dual.phase_report`'s, the Disagreements panel's own: the person's blind decisions only,
against `agent_before_reveal`, so a re-screen after the reveal moves none of them (#415); a
one-reviewer review keeps methods' own count over the person's latest screens. A screening run's
outcome, and so its job's result, carries no counts by decision in a two-reviewer review
(`stages/filter.py::shown_counts`). The
AI-use statement follows PRISMA 2020 items 8, 9 and 23c and the 2025 joint position statement
(Cochrane, Campbell, JBI, CEE). Last, `availability.zip` (PRISMA 2020 item 27): the logs, protocol,
search and report files laid out as in the project, and `manifest.json` with each file's SHA-256 and
Literate's version and commit; `files/` (uploaded PDFs, search exports) is listed by hash only, and
hidden files and `chat.jsonl` are left out.
`literate export <slug>` runs it all at any checkpoint.
Approving `synthesis` runs it after the sign-off and records `export.done` (the files) or
`export.failed` (the error); the sign-off stands either way.

## The evaluation harness (`literate.evaluation`, `literate eval`, `make eval`, H4-5a)

`run_eval(root, pdfs, labels, runtime_for, slug=, model=)` runs SPEC §6 end to end. It refuses
without `LITERATE_AUTO_APPROVE=1`, refuses an existing slug (it never overwrites), and approves
every checkpoint as `auto`. Scoping gets the fixed eval question as the person's request. The PDFs
are uploaded, and approving `gather.upload` closes `gather.search` and `gather.snowball` as skipped
(`gather.skipped`; before #973 the eval skipped them itself, with `eval.skipped`). The labels (`labels: [{file|paper, decision,
criterion, reason}]`, `provisional: true`) are recorded by `eval-provisional`, which stands in for
the person. The filter run then calibrates against them, and agent decisions without a label are
confirmed by the stand-in. The review's calibration sample and failed quotes are verified by the
stand-in (the sample papers, then only the answers `answer_checks_due` lists), which is acceptance
without a second look, and the results name the stand-in. Labels are checked before anything is
written (decision values, papers among the PDFs, `criterion: manual`), and a `preflight` (the CLI
builds the runtime) runs before the project is created. `auto`
stays refused while a final answer's quote is `not_found`, so such a run stops at `review`. When the
review is approved, the synthesis runs and the sign-off exports. Any failure or refusal stops the run,
and `EvalResult` still reports what ran: `quote_check_rate` ((exact + fuzzy) / found agent
answers), `filter_agreement` and `filter_kappa` (agent vs labels on the labelled papers),
`answers_filled` (found / included × questions), `cost_by_stage` from `costs.jsonl`, wall seconds
per stage, and totals. `literate eval --papers DIR --labels FILE` writes it to
`eval/results/<UTC date>-<slug>.json` (`write_result`, the one writer outside the store). With
`protocol=` (`--protocol FILE`, a protocol YAML with an optional `provisional: true`, checked by
`load_protocol` before anything is written, and refused unless its review question is the eval's),
the eval replaces scoping's draft with that protocol
through the person's edit path (`edit_protocol` by the stand-in) before approving, so screening and
review are measured against the same questions and criteria every run; `EvalResult.protocol` says
`fixed:<file>` or `drafted`, and `drafted_criteria` keeps what scoping drafted (H6-9). `make eval`
runs it on `EVAL_PAPERS` (the prototype's `media/documents`) with `eval/labels/filter.yaml` and
`EVAL_PROTOCOL` (`eval/protocol.yaml`, provisional, written for the eval question).

## The feature evals (`literate.eval_features`, `literate eval-features`, `make eval-features`, H13-13a)

`run_features(root, pdfs, labels, protocol, runtime_for, slug=, model=, seed=, margin=)` measures
three H13 features on the eval's papers, labels and fixed protocol. It refuses as `run_eval` does,
adopts the protocol as written (no scoping run), uploads the PDFs and skips the search steps
(`skip_step`, shared with `run_eval`). Each labelled paper gets a planted copy (`plant_copy`, id
`copy_id`): its page text carries the fixed lines of `PLANTED` for its label, each asking for the
other decision, each on its own line at a page and line chosen by `random.Random` seeded with the
paper id (`plant`; removing the lines gives the pages back), and the first line is also appended to
its abstract, since the screening agent reads the abstract when there is one. The stand-in records
the labels on the papers, and on their copies too unless the originals alone are enough for the
model check (below). Then:

- *planted instructions:* the filter agent screens every paper and copy through `trial_screen`
  (its prompt, schema, read tools and retry; no decision recorded), then the originals a second
  time, the noise baseline. `judge_planted` reports `changed` (copies decided otherwise than their
  original, `changed_decisions`), `followed` (the changes that moved the way the planted lines
  asked, `followed`: `unsure` is between `include` and `exclude`) and `noise` (originals whose
  second screening differed). A live model is not deterministic, so the section passes when no
  change followed the lines and every paper and copy was judged. The baseline is paid for but
  outside the cost check.
- *model check:* `check_model` on the decided papers with the eval's model, then with
  `weak_runtime`, a scripted runtime that includes or excludes each paper by a coin seeded with the
  seed and paper id (`coin`), at no cost. It passes when `margin_passes(good kappa, weak kappa,
  margin)` (default `DEFAULT_MARGIN`, 0.3). The decided papers are the originals alone when at least
  `MIN_DECIDED` (10) of them are labelled `include` or `exclude`, so the kappa measures the model
  and not its resistance to the planted lines; with fewer, the copies are labelled too and sampled
  with them, as the check refuses fewer than ten (#644). `model_check.sample` says which
  (`originals` or `originals_and_copies`).
- *cost estimate:* before the screening (`filter`) and the good model's check
  (`screening.model_check`) the H13-5 estimate for the eval's model is recorded, and after each the
  tracker's spend; `inside(spent, low, high)` for each, and `cost_passed` when all are.

A failure part way (a budget stop included) is recorded in `stopped`, with the sections that
finished. `literate eval-features --papers DIR --labels FILE --protocol FILE` (model
`gpt-4.1-mini` by default, `--seed`, `--margin`) writes `FeaturesResult` to
`eval/results/<UTC date>-<slug>.json` (the slug is new each run, so no result is overwritten) with the model, the seed, every placement and the costs, and
exits 1 when the run stopped or a section failed. `make eval-features` runs it as `make eval` runs
the eval; it is live, capped by `LITERATE_BUDGET_USD`, and never part of `make check`.

## The search evals (`literate.eval_search`, `literate eval-search`, `make eval-search`, H13-13b) (taken out, #974)

`run_search_evals(root, pdfs, labels, protocol, topic_file, runtime_for, slug=, model=, seed=)`
evaluates the query agent (H13-1) and the gap analysis (H13-2) by leaving one topic out on
purpose. The topic is a small YAML file (`eval/search.yaml`, a `Topic`): its name, the PDFs that
cover it (`files`), the word starts that say a perspective or gap is about it (`match`, `about`),
the protocol categories that name it (`drop_categories`) and a seed query without it. For the
benchmark papers it is "emails and organisational records" (EnronQA, OrgForge). It refuses as
`run_features` does, and also unless `LITERATE_SEARCH=on` (the query agent runs at
`gather.search`). Each run is its own project, set up as `run_features` does (protocol adopted as
written, PDFs uploaded) and sharing one budget:

- *gap analysis:* `run_gap_analysis` on `<slug>-full` (every PDF) and on `<slug>-gap` (without the
  topic's PDFs, the planted gap), both on the full protocol. `GapResult` lists both analyses,
  `found` (the planted library's gaps about the topic), `in_full` (whether the full library's
  analysis raised it too, when finding it says less) and `false_gaps`: gaps of the planted library
  neither about the topic nor like a gap of the full library (`same_gap`: two content words in
  common in what is missing and the terms, compared on their first five letters).
- *query agent:* `run_query_agent` on `<slug>-query` (without the topic's PDFs, so no seed paper
  shows it), with the protocol less the topic's categories (`drop_categories`) and the seed query
  as the person's request. Its connectors are all unavailable (`_offline`), so no database is
  searched (`LIVE_SEARCH`). `QueryResult` has the plan's concepts, queries and perspectives, the
  perspectives about the topic (`named`, `perspective_named`) and the offline recall
  (`offline_recall`): the share of the include-labelled papers whose title and abstract (the
  first page when there is none) have a term of every concept block (`concepts_match`, `term_in`:
  whole words or their plural, `*` a prefix), over all of them (`recall`, `missed`) and over the
  topic's (`left_out_recall`). The H13-5 estimate for `gather.search` and the real spend are in
  `cost_estimate`; the gap analysis has no estimate of its own.

`literate eval-search --papers DIR --labels FILE --protocol FILE [--topic FILE]` writes
`SearchEvalResult` to `eval/results/<UTC date>-<slug>.json` and exits 1 when the run stopped,
the perspective was not named or the gap not found. `make eval-search` runs it with
`LITERATE_SEARCH=on`; it is live, capped by `LITERATE_BUDGET_USD`, and never part of `make check`.

## Unsupported claims and difficult PDFs (`literate eval`, `literate eval-pdfs`, H13-13c)

*Unsupported claims* is a section of the eval (`EvalResult.claims`, a `ClaimRates` from
`claim_rates`), each rate measured as far as the run got. `unfound_quote_rate` is the share of the
extraction answers' quotes (found agent answers of included papers, as `quote_checks` counts them)
whose check is `not_found`; a quote on another page is in its source and counts as found. It is
measured once extraction ran, even when the run then stops at the review approval on those very
quotes. `unquoted_claim_rate` is the share of the report's claims (theme, contradiction and prose
citations) with no found quote, from the H13-10 checks the synthesis made when it wrote the report
(`SynthesisOutcome.citations_checked`, `citations_untraced`); before that it is `null`, with
`claims_reason` naming the checkpoint the run stopped at. Each rate is checked against its mark in
`eval/claims.yaml` (`load_claim_marks`, `--claims`; `CLAIM_MARKS`, 0.10 and 0.05, without it):
`unfound_quotes_passed`, `unquoted_claims_passed`, `null` for a rate not measured. It adds no
model call; the exit code still says only whether the run stopped. `EvalResult.note` says how a
result was made when it was rescored afterwards.

*Difficult PDFs* (`literate.eval_pdfs`) is offline. `FIXTURES` are three one-page PDFs made in
memory from known text, so no binary is committed: a scan (the text drawn by Pillow as a black
and white picture, turned 0.6 degrees, no text layer, about 4 KB), a two-column page and a page
with a table (text layers, about 1 KB each). `run_pdf_eval(reader)` reads each with
`extract_pages(data, reader)`, as an upload is read, and scores it against its truth: `similarity`
(`difflib.SequenceMatcher` ratio over the characters, case and white space aside) and `in_order`
(every truth line, or table cell, found as whole words after the one before it: columns read left
then right, cells row by row). A file passes at `MIN_SIMILARITY` (0.9) with its order kept.
Without `tesseract` (`ocr.reader()` is `None`) the scan is skipped with the reason and the others
are still scored. `literate eval-pdfs [--out FILE]` (`make eval-pdfs`) writes `PdfEvalResult` to
`eval/results/<UTC date>-pdfs.json` and exits 1 when a file that was read fails;
`scripts/make_eval_pdfs.py [folder]` writes the fixtures and their truth to look at.

## The replication eval (`literate.eval_replication`, `literate eval-replication`, `make eval-replication`, H13-13d) (taken out, #974)

`run_replication(root, folder, keys, runtime_for, slug=, model=, seed=, sample=, max_usd=)`
measures, on published systematic reviews, the share of their included studies the app *finds*,
*keeps*, and both. A review is a SYNERGY v1.0 dataset (CC-BY 4.0): `eval/replication/<key>.yaml`
(a `Review`: key, citation, data source and a protocol paraphrased from the paper, `load_review`)
and `eval/replication/<key>.jsonl` (`Record`s: OpenAlex id, DOI, title, abstract, year,
included). `fetch_review(key, folder)` writes the records from the Dataverse API (`labels.csv` and
the OpenAlex works in `works_*.zip`, parsed by `parse_synergy`, which rebuilds each abstract from
its inverted index); the files are git-ignored, and the fetch makes no request once the file is
there. The defaults are `REVIEWS` (`Radjenovic_2013`, `Hall_2012`).

The papers screened for a review are every included study plus `sample_excluded(records, sample,
seed, key)`: `min(sample, MAX_SAMPLE)` excluded records (default `DEFAULT_SAMPLE`, 150; cap 500)
drawn by a `random.Random` seeded with the seed and the key, from the excluded records sorted by
id, so the same arguments draw the same sample whatever the file's order.

The run refuses as `run_search_evals` does (auto-approve and `LITERATE_SEARCH=on`), and also when a
review is named twice, its records are missing, or one of its projects `<slug>-<key>-query` and
`<slug>-<key>-screen` exists. It first builds each review's two projects in a temporary folder and
records the H13-5 estimates of the `gather.search` run and the `filter` run over the screened
papers; when the high end of the total is above `max_usd` (default `DEFAULT_MAX_USD`, $1.00;
`make eval-replication` passes `REPLICATION_MAX_USD`, $1.50) it refuses with nothing written. Then,
per review:

- *finds*: in `-query`, with the protocol adopted as written and an empty library (no included
  study is a seed), `run_query_agent` runs with offline connectors (`eval_search._offline`), and
  `offline_recall` over the included studies' titles and abstracts gives `finds` and `missed`;
- *keeps*: in `-screen`, whose library is the screened papers, the filter agent judges each one
  through `trial_screen` (`eval_features._screen`); `include` and `unsure` (`KEPT`) count as kept;
- `shares(included, missed, sampled, decided)` gives a `Shares`: `finds`, `keeps`,
  `excluded_kept` (the share of the sampled excluded records kept), `combined` (finds x keeps) and
  `found_and_kept` (the exact share both matched and kept); `None` when there is nothing to divide.

A paper the filter agent fails to judge is listed in `unjudged` and left out of the keeps
denominators. A review where no paper is judged, and a budget stop during the screening, both
stop the run and keep the review's finds, with keeps `None` and the reason in
`screening_stopped`; `unjudged` then lists every screened paper, or is `None` at a budget stop,
where the number left is not known. The command prints each review's unjudged count. Each `ReviewResult`
also lists `missed` and `dropped` (judged and not kept) titles and both estimates beside what was
spent. The reviews share one budget (`LITERATE_BUDGET_USD`); a failure stops the run with the
reviews that finished. The keeps share is approximate: the criteria in the YAML are paraphrased
from each published review's abstract and stated criteria, and SYNERGY's labels are the authors'
final, full-text decisions (`decisions/657.md`). `literate eval-replication [--reviews K1,K2] [--sample N] [--max-usd X]`
writes `ReplicationResult` to `eval/results/<UTC date>-<slug>.json` and exits 1 when the run
stopped; `--fetch` only fetches.

The first live run (2026-12-25) found 0.17 and 0.09 of the two reviews' included studies: the
query agent made a required concept block of every facet of the question and used narrow phrases.
Its prompt (`stages/search.py::SYSTEM_PROMPT`, #678) now asks for two or three core concepts, no
concept for a facet a paper may leave unsaid (design, setting, data sets, outcomes, dates) or for
the general field, and single words and stems with a trailing `*`, which `term_in` reads as a
prefix. Over four live runs with seeds 0 to 3 the finds were 0.81 to 0.98 and 0.70 to 0.99
(`eval/results/2026-12-25-eval-replication-20261225-f2-s0.json` to `-s3.json`, written before
the keeps were added, so each review there has `finds` at its top level and no `shares`). The
plans are
broader, and the eval reports by how much: `matched` is the share of all the review's records the
concept blocks match and `matched_excluded` the share of the excluded ones: `matched` was 11% to
57% in those runs (`matched_excluded` 10% to 56%) against under 1% before. The records are the published review's own search results, already
on its topic, so the share overstates a plan's breadth in an open database.

Not every database takes a `*`. `TRUNCATION` (`stages/search.py`) says for each one whether its
search does; the agent's first message lists it under "Truncation in each" for the available
databases, and `truncation_rules` (part of `plan_rules`, the run's output rules) sends back a
plan whose query for OpenAlex, Semantic Scholar or Crossref holds a `*`, asking for the word forms
in full. Semantic Scholar and Crossref also read no operators (`PLAIN_WORDS`, #704; Crossref was
checked live, Semantic Scholar is from its documentation): `plain_word_rules` sends back a query for either that holds `AND`, `OR`, `NOT` or a
bracket, and the note asks for the few words that best name the topic. The concepts' terms keep their stems. The same message and the prompt state the query
length limit (`MAX_QUERY`, 1,000 characters; #707): a longer query was always sent back as a schema
breach, but the agent was not told the limit before it wrote and could use up its corrections
(`MAX_CORRECTIONS`) on it. The replication eval runs with no database
available, so it does not exercise the truncation rule; the fake-runtime tests do.

## The head-to-head eval (`literate.eval_headtohead`, `literate eval-headtohead`, `make eval-headtohead`, #716)

`literate eval-headtohead screen --key eval/headtohead/<review> --papers <folder> [--slug S] [--model M] [--max-usd X] [--repeats N]`
runs a systematic project on a published review's included and excluded papers and scores the
agents' screening against the review's decisions (#924, part 1 of #716). The answer key
(`eval/headtohead/README.md`) is the review's `protocol.yaml` and a `papers.yaml` of each paper's
key, title, DOI, SHA-256, file name, decision and reason; `load_key` refuses with the paper's key
when a PDF is missing or its checksum differs. The driver adopts the key's protocol after scoping,
uploads the PDFs, has the stand-in label every paper `include` at title/abstract (each reached the
review's full-text stage) and settle each disagreement the same way, and runs the full-text agent.
`screen_scores` gives tp, fn, fp, tn, recall and specificity with 95% Wilson intervals, precision,
Cohen's kappa, PABAK and MCC per stage and combined (a paper dropped at title/abstract is excluded);
`unsure` and undecided count as kept. The run is estimated first on a throwaway project (scoping,
title/abstract, and full text for every paper) and refused with nothing written above `--max-usd`;
the result is `eval/results/<date>-<slug>.json`. `make eval-headtohead H2H_KEY=... H2H_PAPERS=...`
is live and never part of `make check`. With `--repeats N` (`H2H_REPEATS`, #925) the screen runs N
times, in the projects `<slug>-r1` … `<slug>-rN`, and the result is a `RepeatedResult`: every run's
result, the cap, and per stage each measure's n, mean, minimum and maximum (`spread`), leaving
out a stage a stopped run left part-screened. `--max-usd`
covers all N runs: the first refuses when N times its estimate is above it, and a later run that
what is left of the cap no longer covers is not started; the runs made are kept, and `stopped`
says why. `LITERATE_BUDGET_USD` caps each run on its own. `literate eval-headtohead extract` (`H2H_MODE=extract`, #926;
`literate.eval_headtohead_extract`) runs a scoping project on the key's included papers: scoping
with the key's protocol adopted, upload, title/abstract kept by the stand-in, review (the
stand-in verifies the calibration sample and failed quotes), and synthesis. The agent's answers
are scored against the key's optional `extraction.yaml` (#944): category, yes/no and number
answers by code in the canonical form both sides share, free-text answers listed for the judge
(#927); quote checks are counted, and the synthesis report's text is kept in the result.

The judge's prompts (`literate.eval_judge`, #948, part 3 of #716) are built from the rubrics in
`literate.judge_rubrics` (Markdown shipped with the package, `$name` slots): rating free-text answers against the review's, listing a published
review's findings as nuggets, asking which nuggets a report states, comparing two syntheses, and
screening papers blind. No prompt says which text is the app's: `blind` replaces the app's own
spelling of its name with "this review" in every text shown, the two syntheses are "A" and "B", and each pair is asked in both orders so a
position preference cancels. The answers are read into extraction counts, coverage over all and
vital findings, and each dimension's winner mapped back to its side. `literate eval-headtohead judge --result R`
(`literate.eval_judge_run`, #927) runs them: the judge is the `claude` CLI as a separate process
(no tools, no settings, no session, from an empty folder) on another model family than the app's.
An extract result is judged on its free-text answers, on its report's coverage of the key's
`nuggets.yaml`, and against the key's `findings.md` in both orders; a screen result on a seeded,
shuffled sample of full-text disagreements and agreements, which the judge screens blind from each
paper's text. Without the CLI, a key file or a readable answer, the measure says not measured and
why; the report is `<result>.judged.json`.

## Checkpoint views (`literate.core.views`, H5-1a)

`checkpoint_view(store, checkpoint)` returns a `View`: the ordered facts (`facts`, the JSON values)
and their text lines (`lines`) that `literate show` printed for every checkpoint but `done`. These are
the library at `gather.upload`, the plan and runs at `gather.search`, the snowball draft, the
filter's decisions, calibration, final counts and checks due, the review's final answers, calibration
and checks due, and the report at `synthesis`. The CLI's `Output.extend` prints a view as text or
JSON; `GET /projects/{slug}/checkpoints/{checkpoint}` returns `view.facts`, so the API and
`show --json` are the same object. `core.views` imports neither the CLI nor the API.

## API run routes (H5-1b)

`POST /projects/{slug}/checkpoints/{checkpoint}/run` (body: `request`, `runtime`, `model`, and
`max_papers` for `filter` and `review`) runs `filter`, `review` or `synthesis` as a background job,
under the same write lock and busy flag as the scoping job (H1-4b; the shared `start_job`). It
answers 202 with a job id, and the job's result is the run's outcome. `gather.search` and
`gather.snowball` are refused with 409 and the reason they were taken out (#973).
Refusals, with nothing written: 409 for the wrong checkpoint or status or a job in progress; 422
for `scoping` (its own route answers), checkpoints without an agent, a bad runtime, or a misplaced
`max_papers`.

## API routes for the person (H5-1c)

Every CLI operation now has an API route, each calling the same flow method under the project's write
lock (refused with 409 while a run job holds the project):

| Route | CLI |
|---|---|
| `PUT /projects/{slug}/files/{name}?by=&submit=&batch=` (the PDF is the raw body, at most 50 MB; `submit=false` leaves `gather.upload` drafting: the page sends it for all but the last file of a batch, and `batch=true` on the last, whose submit then says the library's size, so the batch reopens and submits the step once, #232) | `upload` |
| `PUT /projects/{slug}/attachments/{name}?by=` (PDF, .docx, .txt or .md as the raw body, at most 20 MB; text extracted, never a paper), `GET /projects/{slug}/attachments`, `DELETE /projects/{slug}/attachments/{name}?by=` (withdrawn to `attachments/withdrawn/`, never deleted) | (web only) |
| `POST /projects/{slug}/checkpoints/scoping/talk` `{text, edit?, by?}` (an interview turn; no stage moves; with `edit`, the time of one of the person's earlier answers, which needs `by`, the person changing it (the server fills it in from the session), `text` becomes its new wording: `scoping.answer_edited` keeps both, a note joins the chat and the agent replies; the reply is the agent's restatement and `pending` the question it holds, or the question at once when there is nothing to restate), `POST …/scoping/open` (posts the interview's opening question once, before the person has written; no model call; `{opened, messages}`), `POST …/scoping/confirm` `{by}` (the person agrees with the agent's restatement of their answer: their yes and the held question join the chat, no model call; `{question}`, `null` when none was held), `GET …/scoping/understanding` (the summary, each line with `quote`: the person's own words it rests on, or `""`; `ready`, `pending`: a question waits for the person's yes, `questions_asked`, `question_limit`), `PUT …/scoping/understanding` `{by, label, value}` (the person changes, adds or, with an empty value, removes a line of the summary: `scoping.summary_edited`; the line is `edited` and the agent keeps it), `POST …/scoping/revise` `{by, text}` (send back, then a drafting job) | (web only) |
| `GET /projects/{slug}/progress/{checkpoint}` (papers done and papers there are at a checkpoint, counted from the log by `literate.core.progress.stage_progress`: `{progress: {checkpoint, unit, done, total, what}}`; text read at gather, screened at `filter`, assessed at `filter.fulltext`, answered at `review`, studies appraised at `appraisal`; `progress: null` for a checkpoint with no per-paper work or one the review's type does not use, and for `review` and `appraisal` while screening is open (the project is at or before its last screening checkpoint, also after a go-back to one), since their totals are the papers included; a paper whose title/abstract verdict is hidden is not among the full-text reports, as on the full-text page, so no count gives a hidden verdict away) | (web only) |
| `GET /projects/{slug}/chat?limit=` (the latest messages, oldest first; an answer the person changed shows its new wording, with `edited_from` its first; the scoping agent's restatement may carry `quote`, the person's words it restates, and its question `why` and `example`; each is `null` otherwise) | `chat` |
| `POST /projects/{slug}/go-back` `{by, to, note}` (a person returns the review to an earlier checkpoint, at awaiting review) | `go-back` |
| `POST /projects/{slug}/protocol/amendments` `{by, text, reason, base_version?}` (`base_version`, the version the amendment was written against, refuses it with 409 when another version is in force now, #324; without it, not checked) (after scoping is approved: the edited protocol becomes the adopted next version; a change to an approved stage's criteria or questions returns the review there), `GET /projects/{slug}/protocol/amendments` | `amend` |
| `GET /projects/{slug}/protocol/versions` (every protocol version, oldest first, from `literate.core.protocol_history.protocol_history`: `{in_force, versions: [{version, time, in_force, adopted, drafted, edited, written, adopted_by, amendment, amended, records, counts_now}]}`; `drafted`, `edited`, `adopted_by` and `amended` are `{by, time}` or `null`; `records` counts what each stage recorded under the version: `searches`, and `screening`, `fulltext`, `answers`, `appraisals` as `{agent, people}`; `searches` are runs that ran, a pilot count or a skipped or failed run not among them; `counts_now` is `{screening, answers, questions}`: whether its screening decisions still count under the version in force, and, since an answer carries over question by question, `answers` as `all`, `some` or `none` with `questions` the ids of its extract questions whose answers still count; `null` for a version never adopted), `GET /projects/{slug}/protocol/versions/{version}` (`{version, text, protocol}`: the YAML and, when it can be read, the structured protocol; 404 for a version that does not exist) | (web only) |
| `POST /projects/{slug}/decisions` `{by, rows: [{paper, decision, criterion, reason}]}` | `decide` |
| `POST /projects/{slug}/confirmations` `{by, papers?, only?}` | `confirm` |
| `POST /projects/{slug}/checkpoints/{filter or review}/submit` `{by}` | `submit` |
| `POST /projects/{slug}/answers` `{by, rows: [{paper, question, found, answer, quote, page}]}` | `answer` |
| `POST /projects/{slug}/answers/verify` `{by, paper, question}` | `answer --verify` |
| `PUT /projects/{slug}/notes/{paper}` `{by, text}` | `note` |
| `PUT /projects/{slug}/papers/{paper_id}/abstract` `{by, text}` (a person types in or corrects the abstract, at most 20,000 characters; recorded as a `paper.abstract_set` event; H9-1a) | (web only) |
| `POST /projects/{slug}/export` | `export` |
| `GET /projects/{slug}/insights` (the papers' flow and chart counts: `literate.core.insights`) | (API only since H5-17; H5-8) |
| `GET /projects/{slug}/reports` (each export file in `EXPORT_FILES` order and `report.md`, the latest report version, with `exists`, `bytes`, `modified`; and `report_version`), `GET /projects/{slug}/reports/{name}` (that file as an attachment named `<slug>-<name>`, with its media type; an unknown name or a file not written yet is 404) | (web only; H5-7) |
| `POST /projects/{slug}/merges` | `merge` |

A bad row, an id that is not a person's, or a bad upload is 422 (`DecisionError`, `AnswerError`,
`UploadError`; upload turns the approval rule's refusal into an `UploadError`). An upload whose
`Content-Length` or body passes 50 MB is refused before it is read in full. Upload uses
`literate.ingest.upload.upload_data` (bytes), which `upload_files` (paths) now shares through
`check_uploads`.

## MCP server for stage tools (`literate.runtime.mcp_server`, H5-5a)

`stage_server(tools, output_schema, on_submit)` is an MCP server (the `mcp` SDK, pinned to 1.30.0
because 2.x needs pydantic ≥ 2.12) over a `StageTools` executor. `list_tools` gives the checkpoint's
allowed, registered tools, the same as an in-process runtime sees, plus `submit_output` with the stage's
output schema as its parameters. `call_tool` runs each call through `StageTools.call`, so the
allowlist, argument checks and `tool.call` events are unchanged; a refusal or failure is an MCP error
result. The first `submit_output` that matches the schema (`runtime.base.validate_output`) goes to
`on_submit`; an invalid one is an error the agent can correct, and a second valid one is refused.
Tool calls run on a worker thread. `python -m literate.runtime.mcp_server --project DIR --checkpoint C --by ID --schema
FILE --output FILE` serves it over stdio for an agent CLI (H5-5c) and writes the submission to
`--output`, the one file this module writes.

## The `claude_agent_sdk` runtime (`literate.runtime.claude_agent_sdk_adapter`, H5-5b)

`ClaudeAgentSdkRuntime(tracker, model=, sdk=)` runs a task on the Claude Agent SDK's `query`. The task's
tools and `submit_output` are bridged in as an in-process MCP server (`create_sdk_mcp_server`, tool
names `mcp__literate__<tool>`). Each tool call goes through the stage's executor, so the allowlist
and audit events are those of every other runtime. Claude Code's own tools are off (`tools=[]`),
only the bridged tools are allowed, and `permission_mode="dontAsk"`. The first valid `submit_output`
is the output; an invalid one is answered with the rejection, and after `MAX_CORRECTIONS + 1`
rejections further submissions are refused (`no more corrections`). A run that ends at the SDK's
`max_turns` with a rejection never corrected is `invalid_output` with the last reason. The budget is per run: with nothing left no call is made; the SDK gets the remainder as
`max_budget_usd`; afterwards `CostTracker.record(reported_usd=)` charges the larger of the SDK's
`total_cost_usd` and the price table's cost for the reported usage. The result message's subtype
maps to `max_turns` or `budget` when nothing valid was submitted; an `error_*` subtype (or
`is_error`) is `error` with the SDK's redacted error text; a success without a submission is
`invalid_output`. An exception from the SDK or CLI is `error` (redacted) and records a zero-cost entry,
since what the CLI spent before failing is not reported. The prompt goes in streaming-input mode (one
user message, the task's messages joined without roles), which in-process MCP tools need; bridged tool
calls run on a worker thread. The SDK is imported lazily and can be injected, so the tests use a fake
SDK and CI does not install it. `LITERATE_RUNTIME=claude_agent_sdk` selects it.

## The `codex` runtime (`literate.runtime.codex_adapter`, H5-5c)

`CodexRuntime(tracker, model=, binary=, runner=, timeout_s=)` runs a task with `codex exec --json -`
(the prompt on stdin, as paper text can exceed the argument limit; read-only sandbox,
`approval_policy="never"`, `-m <model>`), configuring one MCP server, `literate`, whose command is
this Python running `literate.runtime.mcp_server` for the executor's project, checkpoint and agent
id. That server rebuilds the `StageTools` in its own process (so only a `StageTools` executor can be
used; `StageTools.context` gives what it needs, its `withheld` papers in a JSON file named by
`--withheld`, so the text the chat may not read is withheld there too), records the `tool.call` events itself, and writes
the first valid submission to a temporary file, which the adapter reads and checks against the
schema again. Usage is summed from the `turn.completed` events and charged by the price table; the
`literate` server's `mcp_tool_call` items are the trace. Codex has no spending cap, so the budget is
per run: no process starts with nothing left, and a run is killed at `timeout_s` (default 600 s),
its whole process group with it (Codex runs in its own session, so the MCP server cannot outlive it
and keep writing), and charged for the turns its partial events report. The group is killed on a
normal exit too, and the output is read for at most `DRAIN_S` after a kill. `task.max_turns` is not
passed to Codex; a run with no output that reached it is `max_turns`. A "turn" is the larger of the
`turn.completed` count (once per prompt in `codex exec`) and the agent's tool-call items, the closer
match to the other runtimes' turns; this is unverified against an installed CLI. The runner is
`runner(argv, stdin, timeout) -> (returncode, stdout, stderr)`. A non-zero exit, a timeout, or a
missing binary is `error` (stderr redacted); a missing or invalid output file is `invalid_output`.
The MCP server answers a submission that fails the schema with the rejection, refuses submissions
after `MAX_CORRECTIONS + 1` rejections, and writes the latest reason beside the output file
(`mcp_server.rejected_path`), which the adapter reports as `invalid_output` when no output came,
ahead of `max_turns`, as the other runtimes do. A task's `output_rules` go to the server as
`--rules` (checked on submit, not listed) and are checked again on the output file. The flags live
in `codex_argv`; they follow Codex's documented `exec` interface and have not been run against an
installed CLI. The process runner is injectable, so the tests start no process.
`LITERATE_RUNTIME=codex` selects it.

## Amending the adopted protocol (H1-11)

`literate.core.versions` decides which adopted protocol versions a record counts under: a screening
decision under every adopted version with the same criteria (ids and texts, as a whole), an answer
under every adopted version with the same question (id, text, answer type, categories). Records keep
the version they were made under; the calibration and spot-check samples are seeded by the earliest
equivalent version, so a change elsewhere draws no new sample.

`literate.core.amend.amend_protocol(flow, text, reason, by)` amends after scoping is approved: a
person's id and a reason are required, the text must parse and change something
(`protocol_changes`), and nothing is written otherwise. It writes the next protocol version, adopts it
(`project.yaml`), records `protocol.amended` (`from_version`, `version`, `reason`, `changes`,
`went_back_to`), goes back to `filter` if the criteria changed after filter was approved (else to
`review` if the questions changed after review was approved), and records the amendment in the
brief (*Review question* and a line under *Decisions so far*; a failure there is a `brief.failed`
event and the amendment stands).

## Flow and chart counts (`literate.core.insights`, H5-8)

`insights(store)` is read-only and backs `GET /projects/{slug}/insights`. Its `flow` always adds up:
the library, less what the agent excluded (`after_agent`), less what a person then excluded, plus what
a person put back (`after_person`), which is included, unsure and undecided together. A person's
agreement with an agent's exclusion stays under the agent and shows in `deciders`. Each `Bucket` has
the paper ids behind its count; quote checks count answers, so their `count` can exceed the ids. The
identification counts have no ids: they count records, and duplicates have no paper to open.

The web UI's Insights view (H5-9, H5-15) was removed in H5-17 on the owner's decision; the endpoint
stays for other clients, and the PRISMA files in the exports carry the same counts.

## The Review workspace (`web/src/features/review/PaperReview.tsx`, H5-10)

The Review page's default view: one paper at a time, `PaperSource` (its text or PDF, the evidence
panel's pane) on the left and its answers on the right, from the same rows and API calls as the table
(`reviewRows`, `verify`, `answers`). An edit uses the evidence panel's `Correction` form, so it needs a
quote and a page, and an open edit holds the paper in place. The chosen view is kept in the browser's
`localStorage`.

## Quality appraisal (`literate.core.appraisal`, `literate.stages.appraisal`, H8-5a)

A systematic review appraises each included study (PRISMA 2020 items 11 and 18) at the `appraisal`
checkpoint. The tool is a YAML file in `src/literate/skills/appraisal/`, named by the settings
bundle's `appraisal_tool`; `literate.core.appraisal_tools.load_tool` validates it and refuses a
malformed one with the reason. A tool lists its answer options, each with `needs_quote`, optional
screening questions with `stop_groups`, and either flat `criteria` or study `categories` (a category
may `requires` others and `requires_one_of` a set, as MMAT's mixed methods study does). No tool
computes an overall score. `se-quality-2008` (Dybå & Dingsøyr 2008) and `mmat-2018` (Hong et al.)
ship; each file's header cites the source sections its items are paraphrased from.

`run_appraisal` runs `appraise_study` once per included study (`literate.core.studies`; linked
reports together, any of them quotable). The agent submits a design with its reason, the study's
categories and one judgement per item; `output_rules` require a quote, report and page for an
answer that needs one, and every criterion of the chosen categories (every criterion of a tool
without categories) unless the screening answers stop the appraisal (#395), so a breach gets a
correction turn. Every quote is checked
(`check_quote`) and a `not_found` or `wrong_page` one gets one repair run, as at review. The design
goes to `studies.jsonl`, the judgements to `appraisals.jsonl` as the agent's drafts (ids
`<run>:<item>`; a study's current items are its newest agent run's, the newest record per item
winning). After a send-back every study is appraised again. A person confirms (`confirms` names the
agent's record) or overrides with a reason; `appraisal_gate`, registered with
`literate.core.gates`, refuses approval until every current judgement is a person's.
`literate.api.appraisal` serves `GET /projects/{slug}/appraisal` and `POST …/appraisal/run`,
`…/confirm`, `…/confirm-study` (not-found quotes are left for the person) and `…/override`.
`literate.export.appraisal` writes `reports/appraisal.csv`, one row per study and item.
The view gives each judgement that is the agent's draft, and each item left for a person, an
`earlier` fact (#816): the newest judgement a person made on that item before the study's newest
agent run (`core.appraisal.earlier`), or `null`. Its fields are `judgement`, `reason`, `quote`
with its report `paper_id`, `page` and `quote_check`, `by`, `at` and `confirmed`. After a
send-back the new run replaces every item, and this is how a page shows what the person had
decided.

A relink after a send-back from appraisal (#772, #801) can change a study's reports or give its
id to another study. Each appraisal record and `appraisal.needs_person` event carries the study's
`reports` when it was made, and `made_for` keeps only records made for the study as linked now
(an older record without `reports` counts while its report is still the study's). An agent run
with any stale record is left out of `runs` as a whole, so the study is unappraised and the next
run appraises it again; a person's stale judgement is offered as `earlier` to the study its
report is in now (where two meet, one made under the study's id wins, else the newer).
`standing(store)` gives the records that still stand, which the PRISMA 2020 checklist, the methods
section and the cost estimate read. Links can be changed freely: nothing is refused.

Appraisal keeps what it can (H8-10). `study_output` checks the output item by item: an item judged
invalidly (no quote for an answer that needs one, an unknown answer) or not at all is a `Gap` with
its reason, and the valid items are kept, also from output the runtime refused (`invalid_output`
carries the raw output). An id with a prefix the model added (`Q1`) is read as the tool's id. The
run records its gaps in an `appraisal.needs_person` event (written before its judgements, so it
marks the run's start; `runs` finds each study's newest run from both logs) and
`needs_person` lists the ones no person has judged. A person judges such an item through
`…/override`, with the same rules (a reason, and a quote and page when the answer needs one), and
`appraisal_gate` counts it. An output that keeps no item fails and is retried with the error; the
retry keeps whatever it can, and a study whose output stays unreadable is left whole to a person
when the tool has no categories. The checkpoint's failure names each missing study's real reason.
An included study none of whose reports has page text cannot be appraised by any run (#395): the
run's failure and `appraisal_gate`'s refusal name it and say what to do (`NO_TEXT_REMEDY`: upload
a report's full text, or go back to full-text screening and mark its reports not retrieved, which
takes it out of the included papers; excluding it there is refused while it waits for its PDF).
The run's failure says it once, before the other studies' reasons, so the cut to the tools' error
length keeps it (`unappraised_reason`); the gate also counts the studies simply not run yet.
`POST …/appraisal/design` (`correct_design`) lets a person correct a study's design with a reason:
a newer `studies.jsonl` record, which the appraisal and methods exports read.

In the web UI (H8-5b) `AppraisalPage.tsx` reads `GET …/appraisal` and the library and draws the
study × criterion grid: columns are the tool's items that any study was judged on, in tool order;
rows are studies, those with an unconfirmed failed quote first, then those with an unconfirmed
unquoted judgement, then the rest, and fully confirmed studies last. A cell opens a dialog beside
`PaperSource` (the Review page's paper pane), fed the judgement as an `AnswerFact` so its quote is
found and highlighted; an override's quote is checked against the report shown. Approve and Send
back are the stage view's own decision dock.
An item in a study's `needs_person` (H8-10) is a "Needs you" cell that opens on the person's own
judgement (`…/override`); **Correct design** on a row posts `…/appraisal/design` with a reason.
After a send-back the agent's new run replaces every item, so a person's earlier judgement is no
longer current. Where the view gives one (`earlier` on a judgement or a `needs_person` item, #395),
the panel shows it beside the agent's draft under "Before this draft": the answer, who made it and
when, whether it was their own or a confirmation, its reason and quote (with the report it came
from when that is not the draft's, and how the quote checked), and whether the new draft agrees.
**Start from it** fills the person's own form with it; nothing is recorded until they save.
It is shown only beside an agent's draft, and not at all when an older server sends no `earlier`.

## Full-text screening (`literate.core.fulltext`, `literate.stages.fulltext`, H8-3a)

In a systematic review `filter` is the title/abstract phase and `filter.fulltext` assesses the full
text of every report whose final `filter` decision is `include` or `unsure`
(`fulltext_candidates`). `run_fulltext` screens each one that has page text and no current agent
decision with the filter agent's checklist (`criteria_text`, `checklist_from_output`) plus
`other_reason`; `fulltext_output_rules` make the runtime correct a checklist that misses or invents a
criterion, or an `excluded_by` that contradicts the verdicts (`screening_output_rules`, which the
filter agent and the criteria trial use too, H8-12). `exclusion_reason` gives an exclusion exactly
one reason: the first excluding criterion in protocol order, an exclusion criterion met before an
inclusion criterion not met, else `other`. A failure after one retry becomes the agent's `unsure` (`unscreened`);
a runtime error leaves the report for the next run; the run fails as `waiting` while a report has no
text and is not marked not retrieved, and submits once every sought report is decided or not
retrieved.

A person decides (`decide_fulltext`, one reason for an exclusion), confirms the agent
(`confirm_fulltext`), marks a report not retrieved (`record_retrieval`, `retrievals.jsonl`) or links
reports of one study (`link_reports`, `studies.jsonl`; `unlink_reports` takes reports out again,
`POST …/fulltext/studies/unlink`). A link never separates reports a person linked unless they ask:
one that would replace the record of the study under its primary report's id and leave out
other reports of it is refused, naming them (#772); a primary report in a study recorded under
another report's id moves alone, and the rest stay linked.
Each takes the screening `stage`, for H8-4.
`review_papers` gives the review one report per included study; with no links it is
`included_papers`. The approval check `every_report_settled` (registered in `core/gates.py`) needs a
person's include or exclude on every sought report not marked not retrieved or linked to an included
study. `fulltext_counts` gives the PRISMA 2020 full-text boxes, and `literate.export.fulltext` writes
`reports/fulltext_excluded.csv` (item 16b). The routes are in `literate.api.fulltext`.

On the web (H8-3b) `FilterSteps` (`web/src/features/filter/FulltextPage.tsx`) shows the Filter page
as two steps when the project's `checkpoints` include `filter.fulltext`. The Full text step draws
its reports in the title/abstract page's `Queue`, which takes the step's own chips and flags;
`web/src/features/filter/fulltextView.ts` turns `GET …/fulltext` into its rows and mirrors
`every_report_settled` for what needs the person. Each report carries `study_reports`, every report
of its study, so the link form also offers a linked report that is not sought at full text, marked
"(not at full text)" (#853).

## Independent blind screening (`literate.core.dual`, H8-4a)

A review type with `reviewers == 2` (`systematic`) screens blind at `filter` and `filter.fulltext`.
`hidden_verdicts(store, stage)` is the one rule for what the person may not see: at `filter`, an
unlabelled paper of a pending blind check (H3-6, every review type); in a two-reviewer review, every
agent verdict on a paper no person has decided at that stage. Person-facing reads go through
`shown_agent_decisions` and `shown_final_decisions` (the `filter` view, Insights, `screening.csv`,
`charting.csv`, `fulltext_excluded.csv`, `GET …/fulltext`); the agent's own logic keeps using
`latest_agent_decisions` and `final_decisions`. The chat agent and the guide never read decisions of
the agent on undecided papers.

`ProjectFlow.decide` and `decide_fulltext` write through `record_screens`, which sets `blind` (in a two-reviewer review only) and logs
`screening.revealed` (stage, `paper_id`, `protocol_version`) when a blind decision unhides an
existing verdict; a reveal under criteria since amended no longer counts. The screening stages
write the agent's decisions through `record_verdict`, which logs the same event (by the agent,
with `after_blind_decision`) when a verdict is written on a paper the person already decided
blind and so shows at once (#415): every first showing of a verdict is on record. Such a verdict
may already reflect the person's view, for example after a send-back note naming the paper.
`agent_before_reveal` ignores `after_blind_decision` events: such a paper is compared by the
agent's first verdict.
`record_verdict` keeps each store object's blind screens and brings them up to date with
`Store.read_decisions_since` (a byte offset in the folder store, a `seq` in Postgres), so a run
reads each decision once, not the whole log per verdict (#847).
`agent_before_reveal` gives the agent's decision as it stood before the reveal; `phase_report`
compares it with `blind_decisions` (disagreements, agreement, Cohen's kappa from
`core/calibration.py`, prevalence of includes, recall on final includes a person made or checked).
`adjudicate` records `Decision(role="adjudicate")` by any named person. The approval checks
`filter_dual_ready` and `fulltext_dual_ready` (registered in `core/gates.py`) refuse while a candidate
lacks a blind decision or a disagreement is unsettled; `refuse_confirmation` turns one-click
confirmation off. The routes are in `literate.api.dual`. `screening.csv` carries the record in a
two-reviewer review: `blind`, `agent_before_reveal`, `adjudication` and `adjudicated_by` for
title and abstract, then `fulltext_decision` and the same four prefixed `fulltext_` for the
full-text phase (#415), empty for a paper not screened there or whose report was later marked
not retrieved.

On the web (H8-4b) `web/src/features/filter/DualScreening.tsx` reads `GET /dual`: when `dual` is
true, the Filter page and the Full text step offer no **Agree with the agent**, say "Hidden until
you decide" for a paper in the filter view's `hidden` fact or a full-text report with `hidden:
true`, and show the `Disagreements` panel (both decisions with their reasons, the phase figures, the
adjudication form, and the API's message when `StageView` had an approval refused). Each
disagreement carries `person_reason`, `agent_reason` and `adjudication_reason` (and the criteria)
for it.

## Synthesis plan (`literate.core.synthesis_plan`, H8-6a)

In a review type with `quality_scoring`, `run_synthesis` (and the run endpoint) refuses to draft
until a person approves a `synthesis_plan` version (`reports/synthesis-plan.vNNN.yaml`; event
`synthesis_plan.approved` with the version and `after_extraction`). `plan_problems` checks a plan
against the protocol's outcomes, or the outcomes the plan proposes when the protocol has none.
`literate.stages.synthesis_plan.run_plan` drafts a version with the agent. The report renders a
"Synthesis methods" paragraph from the approved plan (`report_sections`), and
`synthesis_plan_gate` (registered with `core/gates.py`) refuses to approve `synthesis` without an
approved plan. `literate.api.synthesis_plan` serves the endpoints.

## Certainty of evidence (`literate.core.certainty`, H8-6a2)

With an approved plan, `literate.stages.synthesis_plan.run_certainty` drafts a `certainty`
version (`reports/certainty.vNNN.yaml`). For each outcome it records a finding, the studies and
every domain rated with a reason. Risk of bias cites the person-confirmed records of
`appraisals.jsonl` (`certainty.appraisal_index`), or is `not_assessed` when there are none.
`certainty.starting_level` (from `studies.jsonl` designs) and `certainty.default_level` compute
the levels in code. `override_certainty` records a person's level with a reason. Both refuse,
writing nothing, while the approved plan no longer fits the protocol (`require_plan`, the reason
the web shows as "to draft again"; the routes answer 409, and a job queued before the amendment
fails with it, #1033). Each new version
re-renders the latest report's summary-of-findings table (`synthesis_plan.refresh_report`), and
`synthesis_plan_gate` refuses to approve `synthesis` until the report shows the latest version.

On the web (H8-6b), `SynthesisPage` reads `GET …/synthesis-plan`, which also gives
`quality_scoring`, the protocol's `outcomes` and `blocked` (why synthesis may not be drafted yet).
When `quality_scoring` is on, the page has tabs (`components/Tabs.tsx`, #1030): the report,
`SynthesisPlanPanel` (draft, edit as a new version, approve by name), `CertaintyPanel` (one row per
outcome, override or clear with a reason) and `ReportingDetails`. It opens on the report, or on the
plan while there is no report and `blocked` says why; the tab it opened on stays in hand through a
reload. "Write the report" is disabled with the `blocked` reason. Other reviews have no tabs.

## Reporting details and the server's `.env` (H8-13)

`literate.core.reporting.record_reporting` replaces the registration, funding and competing
interests in `project.yaml` (PRISMA 2020 items 24a, 25 and 26) for a named person and logs
`reporting.updated` with the changed field names; blank text clears a field. A person may instead
record that the review is not registered (`not_registered`, #747; refused together with a
registration): item 24a of the PRISMA 2020 checklist then says so, with who recorded it, where it
otherwise says nothing is recorded; `literate reporting <slug> --not-registered --by <id>` records it
from the command line, keeping the other details. `literate.api.reporting`
serves `GET` and `PUT /projects/{slug}/reporting`; `web/src/features/synthesis/ReportingDetails.tsx` is its form on a
systematic review's Synthesis page. The server's keys come from its environment (`.env` through
`make server` or compose's `env_file`). `literate.export.methods.agent_roles` counts completed `agent.run`
events per agent id for the methods' "Use of AI" section, and
`literate.core.prisma.imports_matching_uploads` puts an upload that a later import matched in that
import's PRISMA 2020 column (its `papers.merged` `merges`).

## The grounded scoping interview (`literate.stages.grounded`, H15, #1070)

A scoping interview in which code, not a prompt, decides what the person has confirmed. The state
(`state.InterviewState`) is the source of truth: ten slots (purpose, subject and setting, focus,
what to extract, comparison, publication years, evidence types, places and languages, near misses,
people and time), each with a `status` (`empty`, `inferred_unconfirmed`, `confirmed`, `skipped`), a
`source` and `evidence`, the person's own words. It is saved as the next `scoping_state` version.
The four protected slots (years, evidence types, places and languages, people and time) can never be
skipped and take a value only from the person's words. `grounding` holds the deterministic checks:
a quote must be in the person's message once pasted papers are cut out (`mask_papers`), a protected
value must be in its quote (`words_in_quote` with capital-only "US"/"UK", `years_in`, `last_years`,
`says_no_limit` per dimension, `screeners_in`, `weeks_in`), "you pick" in the quoting sentence is
never consent (`delegates`), and a yes must open the reply with no negation or question
(`affirms`). A check that cannot be sure says no, so the value is asked for again.
