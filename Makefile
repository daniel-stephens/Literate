# LITERATE harness — developer targets. `make check` is the gate for every PR (AGENTS.md §3).

VENV      := .venv
PY        := $(VENV)/bin/python
# Interpreters tried, in order, when creating the venv; the first one that is 3.11+ wins (the system
# python3 may be older). Detection runs only inside `setup`, not on every make invocation.
BOOT_CANDIDATES := python3.12 python3.13 python3.11 python3
IS_311 = -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
# Prefer uv (inside the venv, then system) for installs; fall back to pip.
INSTALLER = $(shell if [ -x $(VENV)/bin/uv ]; then echo "$(VENV)/bin/uv pip install --python $(PY) -q"; \
                   elif command -v uv >/dev/null 2>&1; then echo "uv pip install --python $(PY) -q"; \
                   else echo "$(PY) -m pip install -q"; fi)

.PHONY: setup install-dev web-setup check format lint type test load web-check eval eval-features eval-search eval-pdfs eval-parity eval-replication eval-headtohead e2e image image-check image-e2e web server clean

## setup: create .venv (Python 3.11+) and install the package with dev dependencies
setup:
	@if [ -x $(PY) ] && ! $(PY) $(IS_311); then echo "Recreating $(VENV): its Python is older than 3.11"; rm -rf $(VENV); fi
	@if [ ! -x $(PY) ]; then \
	  for p in $(BOOT_CANDIDATES); do \
	    if command -v $$p >/dev/null 2>&1 && $$p $(IS_311); then echo "Creating $(VENV) with $$p"; $$p -m venv $(VENV); break; fi; \
	  done; \
	  test -x $(PY) || { echo "No Python 3.11+ found on PATH (tried: $(BOOT_CANDIDATES))"; exit 1; }; \
	fi
	@$(PY) -m pip install -q --upgrade pip
	@command -v uv >/dev/null 2>&1 || test -x $(VENV)/bin/uv || $(PY) -m pip install -q uv
	@$(MAKE) --no-print-directory install-dev
	@$(MAKE) --no-print-directory web-setup
	@$(PY) -c 'import literate, sys; print(f"literate {literate.__version__} on Python {sys.version.split()[0]}")'

install-dev:
	@$(INSTALLER) -e ".[dev]"

## web-setup: install the web UI's pinned packages (needs Node 22.22+ or 24.15+, and npm)
web-setup:
	@cd web && npm ci --no-audit --no-fund --loglevel=error

## check: everything a PR must pass — format, lint, type check, tests, the web UI (never the live eval)
check: format lint type test web-check

format:
	$(VENV)/bin/ruff format --check src tests

lint:
	$(VENV)/bin/ruff check src tests

type:
	$(VENV)/bin/mypy src

## test: unit tests only; they never call a real LLM or the network. The server's tests need Postgres:
## with no DATABASE_URL set, scripts/dev-db.sh starts the db service of compose.dev.yaml (needs Docker).
WITH_DB = if [ -z "$$DATABASE_URL" ]; then DATABASE_URL=$$(scripts/dev-db.sh) || exit 1; export DATABASE_URL; fi;
test:
	@$(WITH_DB) $(VENV)/bin/pytest

## load: the load and failure tests at full size (H10-7): a 2,000-paper review with five people at
## once and a worker killed mid-run. `check` runs the same tests on 100 papers. Needs Postgres, as
## `test` does. Takes a few minutes. Not part of `check`.
load:
	@$(WITH_DB) LITERATE_LOAD_PAPERS=2000 $(VENV)/bin/pytest tests/server/test_load.py

## web-check: the web UI's lint, type-checked build and tests (AGENTS.md §3)
web-check:
	cd web && npm run lint && npm run build && npm test

## eval: live, budget-capped evaluation on the benchmark papers (SPEC §6). Not part of `check`.
## It sources .env as shell, so .env must hold plain KEY=value lines (no spaces around =).
EVAL_PAPERS ?= ../LiteratureAgent/media/documents
EVAL_LABELS ?= eval/labels/filter.yaml
EVAL_PROTOCOL ?= eval/protocol.yaml
EVAL_SLUG ?= eval-benchmarks-$(shell date -u +%Y%m%d-%H%M)
eval:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
		LITERATE_AUTO_APPROVE=1 $(PY) -m literate eval --papers "$(EVAL_PAPERS)" \
		--labels "$(EVAL_LABELS)" --protocol "$(EVAL_PROTOCOL)" --slug "$(EVAL_SLUG)" \
		--claims eval/claims.yaml

## eval-features: the H13 feature evals (SPEC §6, H13-13a) on the same papers, labels and protocol:
## planted instructions, the custom-model check against a coin-flipping model, and each live run's
## spend against its cost estimate. Live and budget-capped (LITERATE_BUDGET_USD); not part of `check`.
EVAL_FEATURES_SLUG ?= eval-features-$(shell date -u +%Y%m%d-%H%M)
eval-features:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
		LITERATE_AUTO_APPROVE=1 $(PY) -m literate eval-features --papers "$(EVAL_PAPERS)" \
		--labels "$(EVAL_LABELS)" --protocol "$(EVAL_PROTOCOL)" --slug "$(EVAL_FEATURES_SLUG)"

## eval-search: the query-agent and gap-analysis evals (SPEC §6, H13-13b) on the same papers and
## protocol, leaving out the topic of eval/search.yaml. Live and budget-capped; not part of `check`.
## LITERATE_SEARCH=on lets the project reach gather.search; the eval still searches no database.
EVAL_SEARCH_SLUG ?= eval-search-$(shell date -u +%Y%m%d-%H%M)
eval-search:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
		LITERATE_AUTO_APPROVE=1 LITERATE_SEARCH=on $(PY) -m literate eval-search --papers "$(EVAL_PAPERS)" \
		--labels "$(EVAL_LABELS)" --protocol "$(EVAL_PROTOCOL)" --slug "$(EVAL_SEARCH_SLUG)"

## eval-pdfs: the difficult-PDF eval (SPEC §6, H13-13c): a scan, a two-column page and a table,
## made in memory and read through the ingest pipeline (OCR when tesseract is installed). Offline.
eval-pdfs:
	$(PY) -m literate eval-pdfs

## eval-replication: the replication eval on published reviews (SPEC §6, H13-13d): fetches the
## SYNERGY records once (network), then the query agent's finds and the filter agent's keeps on the
## included studies and a sample of the excluded ones. Live, estimated first and refused above
## REPLICATION_MAX_USD; capped by LITERATE_BUDGET_USD; not part of `check`.
REPLICATION_SLUG ?= eval-replication-$(shell date -u +%Y%m%d-%H%M)
REPLICATION_MAX_USD ?= 1.50
REPLICATION_SAMPLE ?= 150
eval-replication:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
		$(PY) -m literate eval-replication --fetch && \
		LITERATE_AUTO_APPROVE=1 LITERATE_SEARCH=on $(PY) -m literate eval-replication --slug "$(REPLICATION_SLUG)" \
		--max-usd "$(REPLICATION_MAX_USD)" --sample "$(REPLICATION_SAMPLE)"

## eval-headtohead: the head-to-head eval's screening half (SPEC §6, #716): a systematic project on a
## published review's included and excluded papers, scored against its decisions. Needs an answer key
## (H2H_KEY) and its PDFs (H2H_PAPERS). Live, estimated first and refused above H2H_MAX_USD; each run
## capped by LITERATE_BUDGET_USD; not part of `check`. H2H_REPEATS runs it that many times and reports
## each measure's mean and range; H2H_MAX_USD covers all of them. H2H_MODE=extract runs the review's
## included papers through review and synthesis instead, scored against the key's extraction.yaml.
## H2H_MODE=judge H2H_RESULT=<result file> runs the independent judge (the claude CLI) on a result;
## without the CLI each judged measure says not measured. Judging a screen result also needs
## H2H_PAPERS; the judge runs without the API keys of .env, on the CLI's own sign-in.
H2H_MODE ?= screen
H2H_SLUG ?= eval-headtohead-$(shell date -u +%Y%m%d-%H%M)
H2H_MAX_USD ?= 2.00
H2H_REPEATS ?= 1
eval-headtohead:
	@test -n "$(H2H_KEY)" || { echo "set H2H_KEY=eval/headtohead/<review>"; exit 2; }
	@test -n "$(H2H_PAPERS)" -o "$(H2H_MODE)" = judge || { echo "set H2H_PAPERS=<folder of the key's PDFs>"; exit 2; }
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
		LITERATE_AUTO_APPROVE=1 $(PY) -m literate eval-headtohead "$(H2H_MODE)" --key "$(H2H_KEY)" \
		$(if $(H2H_PAPERS),--papers "$(H2H_PAPERS)") --slug "$(H2H_SLUG)" --max-usd "$(H2H_MAX_USD)" \
		--repeats "$(H2H_REPEATS)" $(if $(H2H_RESULT),--result "$(H2H_RESULT)")

## eval-parity: the port-parity eval (SPEC §6, H10-8): the eval twice on the same papers, on the
## folder store and on the server's Postgres store (the database as for `test`, the files as for
## `server`), and a report in eval/results/ of both results and every difference; exit 1 when the
## counts differ or a rate is further apart than run-to-run noise. Live: about twice `eval`'s cost.
## Not part of `check`.
PARITY_SLUG ?= eval-parity-$(shell date -u +%Y%m%d-%H%M)
eval-parity:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	if [ -z "$$LITERATE_FILES_DIR" ]; then LITERATE_FILES_DIR="$(SERVER_FILES)"; export LITERATE_FILES_DIR; fi; \
	$(WITH_DB) $(PY) -m literate_server migrate --noinput || exit 1; \
	LITERATE_AUTO_APPROVE=1 $(PY) -m literate_server evalparity --papers "$(EVAL_PAPERS)" \
		--labels "$(EVAL_LABELS)" --protocol "$(EVAL_PROTOCOL)" --slug "$(PARITY_SLUG)"

## e2e: browser tests of a whole review (Playwright, Chromium): the real web UI against the Django
## server on the fake runtime playing web/e2e/script.json, with a new Postgres database, a Celery
## worker on Redis and a new temporary files folder (scripts/e2e_server.py; Postgres and Redis as for
## `test` and `server`, so Docker unless DATABASE_URL and REDIS_URL are set). Both servers are
## started and stopped by the run (web/playwright.config.ts). No LLM, no network service. Not part
## of `check`. LITERATE_API=<address> tests a Django server that is already running instead.
e2e:
	@test -x $(PY) || { echo "Run make setup first"; exit 1; }
	@# downloads Chromium only on the first run (network); later runs find it cached
	@cd web && npx playwright install chromium
	cd web && npx playwright test

## image, image-check, image-e2e: the built image under test (H11-4, compose.ci.yaml; needs Docker).
## `image` builds $(IMAGE). `image-check` runs pytest inside it on the package installed in it, after
## ruff and mypy on the checkout's source with the image's Python (scripts/image-check.sh).
## `image-e2e` starts a stack made only of the image (Postgres, Redis, the web server and the worker,
## on the fake runtime) and walks the browser journeys against the web UI it serves; the stack is
## removed afterwards, or kept with LITERATE_CI_KEEP=1 after a failed journey (the next run removes it first).
## The image tag and the two compose projects are named after the checkout's folder, so worktrees do
## not replace each other's image or stop each other's stack; two `image-e2e` at once need two
## CI_PORTs. CI runs them in two jobs, `image-check` and `image-e2e`. Not part of `check`.
CI_NAME := $(shell basename "$(CURDIR)" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9\n' '-')
IMAGE ?= literate:ci-$(CI_NAME)
CI_PORT ?= 18766
CI_COMPOSE = LITERATE_IMAGE=$(IMAGE) LITERATE_CI_PORT=$(CI_PORT) docker compose -f compose.ci.yaml
CI_CHECK = $(CI_COMPOSE) -p literate-ci-$(CI_NAME)-check --profile check
CI_E2E = $(CI_COMPOSE) -p literate-ci-$(CI_NAME)-e2e
image:
	docker build -t $(IMAGE) .

image-check:
	@$(CI_CHECK) run --rm tests; code=$$?; \
	$(CI_CHECK) down --volumes --remove-orphans >/dev/null 2>&1; exit $$code

image-e2e:
	@cd web && npx playwright install chromium
	@$(CI_E2E) down --volumes >/dev/null 2>&1; \
	$(CI_E2E) up --detach --wait db redis web worker || \
		{ $(CI_E2E) logs --tail 80 migrate e2e-user web worker; $(CI_E2E) down --volumes; exit 1; }
	@(cd web && LITERATE_UI=http://localhost:$(CI_PORT) npx playwright test); code=$$?; \
	if [ $$code -ne 0 ]; then $(CI_E2E) logs --tail 80 web worker; fi; \
	if [ $$code -eq 0 ] || [ "$$LITERATE_CI_KEEP" != "1" ]; then $(CI_E2E) down --volumes >/dev/null 2>&1; fi; \
	exit $$code

## web: the Django server and its worker (`server`, 127.0.0.1:8001) and the web UI's dev server, which
## proxies /api to it, together; open the address Vite prints. Ctrl-C stops all three
web:
	@trap 'kill 0' INT TERM EXIT; \
	$(MAKE) --no-print-directory server & \
	cd web && npm run dev

## server: the Django server (SPEC §3.10) under uvicorn (ASGI) on 127.0.0.1:8001, after its migrations, and the
## Celery worker that runs its jobs; Postgres as for `test`, Redis from scripts/dev-redis.sh unless REDIS_URL is set.
## It reads .env as `eval` does (plain KEY=value lines), so the keys there reach the runtimes, and serves
## the built web UI (web/dist, from `npm run build`) at http://127.0.0.1:8001/ too. Uploaded files and page
## text go to LITERATE_FILES_DIR, by default $(SERVER_FILES) (git-ignored), for the server and the worker alike.
SERVER_FILES := $(CURDIR)/.run/server-files
server:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	if [ -z "$$LITERATE_FILES_DIR" ]; then LITERATE_FILES_DIR="$(SERVER_FILES)"; export LITERATE_FILES_DIR; fi; \
	$(WITH_DB) if [ -z "$$REDIS_URL" ]; then REDIS_URL=$$(scripts/dev-redis.sh) || exit 1; export REDIS_URL; fi; \
	$(PY) -m literate_server migrate --noinput || exit 1; \
	trap 'kill 0' INT TERM EXIT; \
	$(VENV)/bin/celery -A literate_server.celery worker --loglevel=INFO --concurrency=2 & \
	$(VENV)/bin/uvicorn literate_server.asgi:application --host 127.0.0.1 --port 8001 \
		--reload --reload-dir src --timeout-graceful-shutdown 5

clean:
	rm -rf $(VENV) .mypy_cache .ruff_cache .pytest_cache build *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
