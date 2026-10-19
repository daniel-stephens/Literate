# LITERATE harness — developer targets. `make check` is the gate for every PR (AGENTS.md §3).

VENV      := .venv
PY        := $(VENV)/bin/python
# First interpreter on PATH that is 3.11 or newer (the system python3 may be older).
BOOT_PY   := $(shell for p in python3.12 python3.13 python3.11 python3; do \
                 command -v $$p >/dev/null 2>&1 && $$p -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' && { echo $$p; break; }; done)
# Prefer uv (inside the venv, then system) for installs; fall back to pip.
INSTALLER = $(shell if [ -x $(VENV)/bin/uv ]; then echo "$(VENV)/bin/uv pip install --python $(PY) -q"; \
                   elif command -v uv >/dev/null 2>&1; then echo "uv pip install --python $(PY) -q"; \
                   else echo "$(PY) -m pip install -q"; fi)

.PHONY: setup install-dev check format lint type test eval web clean

## setup: create .venv (Python 3.11+) and install the package with dev dependencies
setup:
	@test -n "$(BOOT_PY)" || { echo "No Python 3.11+ found on PATH"; exit 1; }
	@test -x $(PY) || $(BOOT_PY) -m venv $(VENV)
	@$(PY) -m pip install -q --upgrade pip
	@command -v uv >/dev/null 2>&1 || test -x $(VENV)/bin/uv || $(PY) -m pip install -q uv
	@$(MAKE) --no-print-directory install-dev
	@$(PY) -c 'import literate, sys; print(f"literate {literate.__version__} on Python {sys.version.split()[0]}")'

install-dev:
	@$(INSTALLER) -e ".[dev]"

## check: everything a PR must pass — format, lint, type check, tests (never the live eval)
check: format lint type test

format:
	$(VENV)/bin/ruff format --check src tests

lint:
	$(VENV)/bin/ruff check src tests

type:
	$(VENV)/bin/mypy src

## test: unit tests only; they never call a real LLM or the network
test:
	$(VENV)/bin/pytest

## eval: live, budget-capped evaluation on the benchmark papers (SPEC §6). Not part of `check`.
eval:
	@echo "make eval: the evaluation run is implemented in backlog item H4-5."
	@echo "It will use OPENAI_API_KEY and stop at LITERATE_BUDGET_USD (default 25)."
	@exit 1

## web: run the web UI dev server (arrives with backlog item H5-2)
web:
	@if [ -d web ]; then cd web && npm run dev; \
	else echo "make web: the web UI is implemented in backlog item H5-2 (web/ does not exist yet)."; exit 1; fi

clean:
	rm -rf $(VENV) .mypy_cache .ruff_cache .pytest_cache build *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
