# Changelog

All notable changes, newest first. Each PR adds a line under "Unreleased".

## Unreleased
- H0-7 (#16): settings bundles (`literate.core.review_types`: `ReviewSettings`, `HumanChecks`, built-in `scoping`/`systematic`/`rapid` bundles, `get_bundle`, `validate_bundle`); `ProjectStore.create` validates the review type and bundle and `store.settings` returns the project's bundle.
- H0-6b (#14): the read tools `read_brief`, `read_protocol`, `list_papers`, `read_paper_pages` and `search_paper_text` (`literate.tools.read_tools`), BM25 page search without a new dependency (`literate.tools.textsearch`), `register_read_tools` and `literate.tools.default_registry()`.
- H0-6a (#12): tool registry (`literate.tools.registry`: `Tool`, `ToolRegistry`, `ToolContext`, `ToolError`, reserved names `approve`/`send_back`/`submit_output`), per-checkpoint allowlists (`literate.tools.allowlists`) and the `StageTools` executor that enforces the allowlist, validates arguments against the tool's JSON schema, turns every failure into an error result and records a `tool.call` event per call.
- H0-5 (#10): `openai` runtime adapter (Chat Completions with function tools, `submit_output` for schema-validated output, retries with backoff, real usage recorded per call; `length` and `content_filter` finishes and empty answers are failures), runtime selection by `LITERATE_RUNTIME`, recorded fixtures; `openai` and `httpx2` dependencies. Cost tracker: dated snapshot model names (`gpt-4o-mini-2024-07-18`) are priced as their base entry via `CostTracker.resolve_model`; `gpt-5-pro`, `o3-pro` and the deep-research models added to the price table.
- H0-4 (#8): runtime contract (`literate.runtime.base`: `AgentTask`, `AgentResult`, `ToolExecutor`, `AgentRuntime`, `prompt_hash`, `validate_output`), `CostTracker` with budget enforcement and `costs.jsonl` records, and the `fake` runtime for tests; `jsonschema` dependency.
- H0-3 (#6): stage machine (`literate.core.machine`) with the checkpoint order in `literate.core.stages`, approve/send-back/fail transitions, the human-only approval rule with `LITERATE_AUTO_APPROVE=1` for the eval, event-sourced persistence and resume.
- H0-2 (#3): `ProjectStore` (`literate.core.store`) with the SPEC §3.1 folder layout, versioned brief/protocol/report documents, append-only JSON-lines logs, atomic file writes, validated slugs and ids; pydantic record models in `literate.core.models`; `docs/architecture.md`.
- H0-1 (#1): repository scaffold — `src/literate` package layout, `tests/`, `Makefile` (`setup`, `check`, `test`, `eval`, `web`), ruff/mypy/pytest configuration, extended `.gitignore`, GitHub Actions CI running `make check`.
- Project operating manual, specification, decisions and review tooling.
