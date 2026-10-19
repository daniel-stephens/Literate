# Literate

The engine for LITERATE, an end-to-end literature review agent: a pipeline of six stages (scoping, gather,
filter, review, synthesis), each drafted by an agent and approved by a person, with every decision, quote
and cost saved to the project folder.

This repository is built autonomously by coding agents. Start with:
- `KICKOFF.md`: how to start a run
- `AGENTS.md`: how the agents work (issues, PRs, independent review, merge)
- `docs/SPEC.md`: what is being built, and the backlog
- `docs/architecture.md`: how the built parts work (project store, …)
- `docs/DECISIONS.md`: decisions so far
- `docs/PROGRESS.md`: what has been done

## Quick start (developers)

```
make setup    # creates .venv with Python 3.11+ and installs the package with dev dependencies
make check    # ruff format --check, ruff check, mypy src/, pytest — the gate for every PR
make test     # unit tests only (never call a real LLM or the network)
make eval     # live, budget-capped evaluation (backlog H4-5); never part of `make check`
make web      # web UI dev server (backlog H5-2)
```

Layout: `src/literate/{core,runtime,tools,stages,connectors,ingest,export,api}` (see `docs/SPEC.md` §3),
`tests/` mirrors it. API keys are read from the environment or a git-ignored `.env` (AGENTS.md §5).
