# Decisions

Each entry: date, decision, reason, who decided. Agents add entries for assumptions they make; a human may
overturn any entry marked `assumed`.

| Date | Decision | Reason | By |
|---|---|---|---|
| 2026-09-24 | LITERATE is a new system; the prototype in `../LiteratureAgent/` is a source of parts, not a foundation | Prototype's agent framework, workflow engine and data model don't fit a project-based review | Owner (design doc) |
| 2026-10-18 | Build a rough version of all six stages first, then deepen each | Shows real problems early | Owner |
| 2026-10-18 | Start with the agent harness; decide the product stack later | Test the agents on real papers before building the product | Owner |
| 2026-10-18 | First test set: the papers in the prototype's `media/documents/` | Already available | Owner |
| 2026-10-18 | Cover both biomedical and computer-science databases | Owner's target users span both | Owner |
| 2026-10-18 | Support scoping, systematic and rapid reviews as settings bundles on one pipeline; build scoping first, then systematic, then rapid | Same stages, different strictness; scoping fits the test set and is least strict | Owner |
| 2026-10-18 | Reporting standards: PRISMA-ScR + JBI (scoping), PRISMA 2020 + PRISMA-S with Cochrane or Kitchenham (systematic), PRISMA-RR when published (rapid); PRISMA-P-style protocol for all | Standard practice | Owner |
| 2026-10-18 | Harness must run on several runtimes (Anthropic API, OpenAI API, Claude Agent SDK, Codex); stage logic stays vendor-neutral | Owner wants it to work on Claude Code, Codex, etc. | Owner |
| 2026-10-18 | Thin web UI: FastAPI + React, four screens | Reviewing many decisions and an answer grid needs tables, not a terminal | assumed |
| 2026-10-18 | Eval review question: "How are large language models evaluated on multi-step reasoning and investigation over long documents or narratives?" | Fits the benchmark papers in `media/` | assumed |
| 2026-10-18 | Eval filter labels written by the Lead from abstracts, marked provisional, until a human provides real ones | No hand-made labels available yet | assumed |
| 2026-10-18 | Answers are free text plus an optional type per question (yes/no, number, category) | Lets answers line up in a table without forcing types | assumed |
| 2026-10-18 | An uploaded question list merges with the agent's draft (duplicates flagged), rather than replacing it | Keeps the user's questions and the agent's additions visible | assumed |
| 2026-10-18 | Full text: open access plus PDFs the user uploads | Paywalled retrieval is out of scope | assumed |
| 2026-10-18 | Repository, folder and project are named **Literate** (GitHub repo `Literate`, folder `~/Desktop/Literate`, next to the prototype) | Owner's request | Owner |
| 2026-10-18 | Only an OpenAI key is available: the harness's default runtime is `openai`; the `anthropic` adapter is built later and tested with the fake runtime only | No Anthropic API key | Owner |
| 2026-10-18 | `make setup` uses the first of `python3.12`, `python3.13`, `python3.11`, `python3` that is 3.11+, because the machine's default `python3` is 3.8; `uv` is installed into `.venv` with pip instead of system-wide | Never install software outside the repository; AGENTS §4 allows the pip fallback | assumed |
| 2026-10-18 | Only Claude Code is installed, so the Reviewer is a fresh non-interactive `claude -p` process rather than Codex | AGENTS §1 allows one tool when the other is absent | assumed |
| 2026-10-18 | One local process owns a project folder at a time: `ProjectStore` does no cross-process locking in v0; the stage machine serialises writes within the process | Single local user (SPEC §4); locking can be added behind the same interface later | assumed |
| 2026-10-18 | Store error classes carry an `Error` suffix (`InvalidNameError`, `ProjectNotFoundError`, `ProjectExistsError`, `UnknownRecordError`) | The repo's ruff rule N818 requires it | assumed |
| 2026-10-18 | The `gather` sub-steps are full checkpoints named `gather.upload`, `gather.search`, `gather.snowball`; `project.yaml` `current_stage` holds the checkpoint name | SPEC §3.2 gives each sub-step its own checkpoint; one ordered list keeps the machine simple | assumed |
| 2026-10-18 | The `project` checkpoint is the user confirming the project settings: `literate new` drafts and submits it, the user approves it | Keeps every checkpoint on the same transitions; no special case for the first stage | assumed |
| 2026-10-18 | `events.jsonl` is the source of truth for stage state; `project.yaml` is a cache repaired on start | A crash between the two writes must not lose or invent a transition | assumed |
| 2026-10-18 | Approver ids `""`, `agent`, `system` are rejected; any other non-empty string is a human id; `auto` needs `LITERATE_AUTO_APPROVE=1` | No accounts in v0 (SPEC §4); the machine still refuses the ids agents use | assumed |
| 2026-10-18 | `AgentRuntime.run(task, tools)` takes the tool executor as a second argument; `AgentTask` stays a plain serialisable record | The Claude Agent SDK and Codex adapters (H5-5) hand the task to another process, which a callable inside it would prevent | assumed |
| 2026-10-18 | The cost tracker is seeded from the project's `costs.jsonl` and the budget applies per tracker; an unknown model is priced at a conservative fallback rate | One project per eval run; a typo in a model name must over-estimate, not under-estimate | assumed |
| 2026-10-18 | Stage output schemas are JSON schema, validated with the `jsonschema` package | Non-Python runtimes (Codex via MCP) must be able to receive the schema | assumed |
| 2026-10-18 | The `openai` runtime uses the Chat Completions API with function tools (not the Responses API) | Matches the prototype's `llm_service.py`, fully supported by the pinned SDK, maps one-to-one onto `ToolCall`/`ToolResult` | assumed |
| 2026-10-18 | A stage's final output is returned through a synthetic `submit_output` tool whose parameters are the output schema | Uniform across tool-calling APIs; avoids strict-schema restrictions of `response_format`; the same pattern will serve the `anthropic` adapter | assumed |
| 2026-10-19 | Tool allowlists are keyed by checkpoint (`gather.search`, `gather.snowball`), not by stage | The gather sub-steps need different tools; the machine already works on checkpoints | assumed |
| 2026-10-19 | An allowlist may name a tool that is not registered yet; `StageTools.specs()` offers only the registered ones and a call to an allowed-but-missing tool is an error result (`not implemented yet`) | Lets a stage be wired before every tool exists (read tools are H0-6b, write tools come with their stages) without a stage ever seeing a tool it is not allowed | assumed |
| 2026-10-19 | Tool names `approve`, `send_back` and `submit_output` are reserved and cannot be registered | Design rule 1 in code: an agent can never be handed an approve tool; `submit_output` is the runtime's synthetic output tool | assumed |
| 2026-10-19 | The `tool.call` audit event records argument keys, outcome and sizes, not argument values or outputs | The event log is a summary (SPEC §3.1); paper text and drafts would bloat it and are stored elsewhere | assumed |
| 2026-10-19 | `search_paper_text` is BM25 over pages, implemented in the repo, no embeddings in v0 | Enough to send an agent to the right page; deterministic, which the eval needs; no new dependency or model call | assumed |
| 2026-10-19 | Read tools cap their output (`list_papers` 100/500 per page, `read_paper_pages` 40 000 characters with `truncated: true`, `search_paper_text` 10/50 hits) and a missing brief or protocol is a tool error, not empty text | One tool result must not blow the prompt or the budget; an agent must know when there is nothing to read rather than treat a blank as content | assumed |
| 2026-10-19 | Bundle values: scoping = 1 reviewer, agent may not exclude alone, human checks `unsure_and_includes`, no quality scoring, PRISMA-ScR, calibration 20; systematic = 2 reviewers, `all`, quality scoring, PRISMA-2020+PRISMA-S, calibration 20, `doi` required; rapid = 1 reviewer, agent may exclude alone, `spot_check:0.2`, PRISMA-RR-draft, calibration 10 | The Lead's reading of SPEC §3.3 and the owner's reporting-standards decision; a human can change a value without touching stage code | assumed |
| 2026-10-19 | `human_checks` is stored as the spec's string (`spot_check:0.2`) and parsed on demand; `spot_check` requires no single decision by rule, the filter stage draws the sample | `project.yaml` and the docs show the same text; sampling needs the whole decision set | assumed |
| 2026-10-19 | `ProjectStore.create` validates the review type and bundle; opening an existing folder does not, `store.settings` does | A project made by a newer build must still open for inspection; using its bundle is what needs the bundle to exist | assumed |
