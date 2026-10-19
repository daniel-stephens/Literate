# Changelog

All notable changes, newest first. Each PR adds a line under "Unreleased".

## Unreleased
- H0-5 (#10): `openai` runtime adapter (Chat Completions with function tools, `submit_output` for schema-validated output, retries with backoff, real usage recorded per call), runtime selection by `LITERATE_RUNTIME`, recorded fixtures; `openai` dependency.
- H0-4 (#8): runtime contract (`literate.runtime.base`: `AgentTask`, `AgentResult`, `ToolExecutor`, `AgentRuntime`, `prompt_hash`, `validate_output`), `CostTracker` with budget enforcement and `costs.jsonl` records, and the `fake` runtime for tests; `jsonschema` dependency.
- H0-3 (#6): stage machine (`literate.core.machine`) with the checkpoint order in `literate.core.stages`, approve/send-back/fail transitions, the human-only approval rule with `LITERATE_AUTO_APPROVE=1` for the eval, event-sourced persistence and resume.
- H0-2 (#3): `ProjectStore` (`literate.core.store`) with the SPEC §3.1 folder layout, versioned brief/protocol/report documents, append-only JSON-lines logs, atomic file writes, validated slugs and ids; pydantic record models in `literate.core.models`; `docs/architecture.md`.
- H0-1 (#1): repository scaffold — `src/literate` package layout, `tests/`, `Makefile` (`setup`, `check`, `test`, `eval`, `web`), ruff/mypy/pytest configuration, extended `.gitignore`, GitHub Actions CI running `make check`.
- Project operating manual, specification, decisions and review tooling.
