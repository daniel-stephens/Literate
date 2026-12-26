# Literate

The engine for LITERATE, an end-to-end literature review agent: a pipeline of stages (scoping, gather,
filter, review, synthesis, and appraisal in a systematic review), each approved by a person, with an
agent drafting where there is something to draft, and every decision, quote and cost saved to the
project folder.

## Quick start (researchers)

A scoping review in the web UI, from a question to a report you can cite. You decide at every
step; the agents draft, and nothing moves on until you approve it.

1. **Start the app.** `make setup` once, then `make web` (it needs Docker running, for Postgres and
   Redis), and open the address it prints (usually http://localhost:5173). Log in, and create a
   project: every decision is recorded under your account's name, shown in the header. The band
   under it says where the review is ("Scoping · waiting for you"), and the Project page shows the
   LLM in use and the spending so far. The agent's chat is beside every page; on Filter and Review,
   where the page needs the width, it starts hidden and **Chat** opens it.
2. **Scoping: the protocol.** Describe your review in the chat; the agent asks a few questions,
   then **Draft the protocol** writes the research questions, what to extract from each paper, and
   the inclusion and exclusion criteria. Edit it with **Edit protocol** or send it back. Before
   you approve, **Try the criteria on your papers**: the filter agent screens the papers you
   uploaded against the draft criteria (nothing is recorded), so a criterion that would exclude
   your own papers shows up now, not after screening.
3. **Gather: your papers.** Upload the PDFs (or add them on the Project page, or under Scoping's
   **Sources** tab). On a server set up with database search (`LITERATE_SEARCH=on`, as
   `docs/DEPLOY.md` sets it), **Next: search the databases** goes on, with or without uploaded
   papers: the agent drafts the queries and keywords from your questions and names the perspectives
   they miss; you edit them, add your own, approve them, and approve the results. Where search is
   off (the default when you run it yourself), papers come in by upload only and **Next: screen the
   papers** approves the library.
4. **Filter: screening, and earning trust.**
   - Label the calibration papers yourself: Include, Exclude or Unsure, the criteria it rests on
     and a reason, and optionally **Your note** on what tipped it. You never see the agent's
     verdict on a paper before you label it.
   - **Learning rounds** (optional): label 5, then **Start the next round**: the agent tries
     papers with your guide and picks the 5 it is least sure of for you, until 20 are labelled.
   - **Your screening guide**: **Draft a guide from my decisions** turns your labels, reasons and
     notes into rules, each citing the papers it came from; **Adopt this guide** puts it in force.
   - **Blind check**: label 10 more papers the guide never learned from. The agent screens the
     rest alone only if it agrees with you there (Cohen's kappa at least 0.7); otherwise you
     choose another round, going ahead with a reason (reported in the checklist), or deciding
     the rest yourself.
   - **Run the filter agent**, then check what the review type asks you to (for a scoping review:
     its includes and unsures). Papers it could not screen come to you. When you overturn it, the
     next guide learns from that; **Re-screen with guide vN** applies a new guide to the papers it
     decided alone. Approve the screening.
5. **Review: answers with evidence.** **Run the review agent**: it answers each question for each
   included paper with a quote and page, and every quote is checked against the paper's text. You
   check a calibration sample and any answer whose quote did not match, then approve.
6. **Synthesis: the report.** **Write the report**: themes, gaps and contradictions for each
   question, every claim citing its papers; each citation opens the paper's quotes beside the
   text. Approving signs it off and writes the files.

**What you get** (the Synthesis page's Downloads, and `reports/` in the project folder): the report,
the PRISMA flow and counts, the screening record and the charting table (CSV), the references
(BibTeX), the search-strategy appendix, and the PRISMA-ScR checklist filled from what the project
recorded, including the calibration and the blind check. **View** opens any of them but the zip on the
page: Markdown with its headings and tables, CSV as a table, JSON indented.

**Cost.** Each agent call is costed and capped by the budget on the Project page. The recorded
evaluation runs (`eval/results/`) cost $0.09 to $0.15 each with gpt-4o-mini on 20 papers, and $1.62
to $2.24 with gpt-4.1; not every run reached the report, and they predate guide drafting, learning
rounds and the blind check, which add calls. Cost grows with the number of papers; a local LLM costs
nothing.

**Not in this version.** Database search and snowballing are switched off unless the server sets
`LITERATE_SEARCH=on`: otherwise papers come in by upload, or from the export of a search you ran
yourself. Rapid reviews exist as settings only.

### A systematic review

Choose **Systematic** when you create the project. The scoping steps above stay; these differ, in
order (`docs/architecture.md` has the detail):

1. **Your searches.** Run each search in the database yourself and import its export (RIS,
   MEDLINE `.nbib`, BibTeX or CSV) on the Gather page (**Import a database export**) with the exact
   query and date. Upload the PDFs you have; a PDF that matches an imported record is attached to it.
2. **Two screening steps, blind.** At title and abstract, and again at full text, you decide every
   paper without seeing the agent's verdict ("Hidden until you decide"); the agent screens on its
   own. This is one person and an agent, not two people, and the reports say so. Where you differ,
   the **Disagreements** panel shows both reasons and a person (you or a second named person)
   adjudicates. The **Full text** step runs the full-text agent, takes one reason per exclusion,
   and lets you mark a report not retrieved or link reports of one study.
3. **Appraisal.** **Run the appraisal agent**: it judges each included study against the
   appraisal tool, quoting the paper; you confirm or override every judgement before approving.
4. **Synthesis plan and certainty.** On the Synthesis page, **Draft the plan with the agent**
   (which studies are combined, and how), edit it and approve it; then **Rate certainty with the
   agent** for each outcome and override any level with a reason. The report waits for an approved
   plan.
5. **Registration, funding and competing interests.** Record them in the form on the Synthesis
   page (or `PUT /projects/{slug}/reporting`); the PRISMA 2020 checklist reports them. If the review is
   not registered, say so (the form's box, or `literate reporting <slug> --not-registered --by <id>`):
   the checklist then states it instead of leaving item 24a open.
6. **Exports.** As for a scoping review, plus the PRISMA 2020 checklist
   (`prisma_2020_checklist.md`), the two-phase PRISMA 2020 flow, the full-text exclusions with
   reasons (`fulltext_excluded.csv`) and the appraisal table (`appraisal.csv`). `methods.md` names
   every role the agents had, from the log.

From the command line (scoping, full text, appraisal and synthesis are on the web pages above):

```
literate new my-sr --name "Pair programming and defects" --type systematic
literate approve my-sr project
literate import my-sr scopus.ris --source Scopus --query "TITLE-ABS-KEY(pair programming)" --date 2026-12-01
literate approve my-sr gather.upload
literate decide my-sr p-1a2b3c exclude --criterion E1 --reason "not empirical"
literate status my-sr
literate export my-sr
```

Keys go in a git-ignored `.env` at the repository root (copy `.env.example` and uncomment the keys
you fill in; `OPENAI_API_KEY=...`): `make web` and `make server` read it (the file wins over your
shell, as in `make eval`), and so do the `web` and `worker` services of `compose.dev.yaml`. On a
laptop the server keeps uploaded files and page text in `.run/server-files` of the checkout
(git-ignored); `LITERATE_FILES_DIR` moves them.

## For developers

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
make check    # ruff format --check, ruff check, mypy src/, pytest, and the web UI's lint, build, tests
make test     # unit tests only (never call a real LLM or the network); the server's need Postgres
make web      # the Django server, its worker and the web UI's dev server together (Vite proxies /api)
make server   # the Django server and its Celery worker on 127.0.0.1:8001, which also serves web/dist
make eval     # the live, budget-capped evaluation (SPEC §6); never part of `make check`
make eval-features  # planted instructions, the model check and the cost estimate (live); never part of `make check`
make eval-parity  # the eval on the folder store and on Postgres, compared (two live runs); never part of `make check`
make e2e      # browser tests of a whole review on the fake runtime; never part of `make check`
make load     # load and failure tests on a 2,000-paper review (a few minutes); `make check` runs them on 100
make image && make image-check && make image-e2e   # build the Docker image, then run the Python checks inside it and the browser tests against it
```

`make check` and `make test` need Postgres for the server's tests: with Docker running they start the
`db` service of `compose.dev.yaml` themselves; without Docker, set `DATABASE_URL` to a Postgres database
you may create databases in (CI does this), or they stop and say so.

Scanned PDFs are read by text recognition (OCR) when the `tesseract` program is installed
(`brew install tesseract`, or `apt-get install tesseract-ocr`; the Docker image has it). Without it
a scanned paper is refused with a message saying so, and the test on the real program is skipped.

### The server in Docker

The Django server (`src/literate_server`, SPEC §3.10) serves the API under `/api` and the built web
UI everywhere else (`LITERATE_WEB_DIR`, default `web/dist`; hashed `assets/` files are cached for a
year, `index.html` is revalidated); it is the only server (FastAPI and `literate serve` were
removed in H10-6b). To run it with Postgres and Redis:

```
docker compose -f compose.dev.yaml up --build     # then http://localhost:8001/ (and /api/health)
docker compose -f compose.dev.yaml down           # add -v to delete the database volume too
```

The stack runs `web` (uvicorn with `LITERATE_WEB_WORKERS` processes, default 2), `worker` (the Celery
worker that runs stage runs and other jobs, from Redis), `db`, `redis`, and a one-off `migrate`. The code
under `src/` is mounted; after a change, `docker compose -f compose.dev.yaml restart web worker` (uvicorn
cannot reload with several processes; `make server` runs one process with reload, and a worker). A job
cut off by a stopped worker is recorded as failed when the worker starts again. Postgres is published on a free
port of 127.0.0.1 (`docker compose -f compose.dev.yaml port db 5432` shows it; `LITERATE_DB_PORT` fixes
one); `LITERATE_WEB_PORT` moves the server from 8001. Settings come only from the environment:
`LITERATE_ENV` (`dev`, `staging`, `production`; debug only in `dev`), `DATABASE_URL`, `REDIS_URL`,
`DJANGO_SECRET_KEY` and `DJANGO_ALLOWED_HOSTS` (both required outside `dev`), `LITERATE_FILES_DIR`,
`LITERATE_WEB_DIR`, and the keys of `.env.example`, which `web` and `worker` read from `.env` when
there is one.
`python -m literate_server <command>` (or `./manage.py`) runs Django's management commands. The image
(`docker build .`) builds the web UI and runs the server as a non-root user.

### Accounts (logins)

Every `/api` route needs a logged-in account (H12-1); only `/api/health` and the log-in itself are
open. The web UI's own files are served to anyone (it holds no data); django-ninja's docs page and
schema (`/api/docs`, `/api/openapi.json`) are not served at all. There is no sign-up page: whoever
runs the server creates each account. Create the first one after `migrate` (`make server` runs it), from the checkout or in the container:

```
.venv/bin/python -m literate_server adduser dana                     # asks for the password twice
.venv/bin/python -m literate_server adduser ada --admin              # an admin (Django superuser)
printf '%s\n' "$PASSWORD" | .venv/bin/python -m literate_server adduser dana --password-stdin
.venv/bin/python -m literate_server createsuperuser                  # Django's own, also works
.venv/bin/python -m literate_server changepassword dana              # a new password
docker compose -f compose.dev.yaml exec web python -m literate_server adduser dana
```

`adduser` reads the password from standard input (`--password-stdin`), else `LITERATE_NEW_PASSWORD`,
else asks at the terminal; it never prints it. Passwords need 12 characters or more and may not be
common or all digits. (`make server` and the commands above need `DATABASE_URL`: `make server` sets
it; otherwise `export DATABASE_URL=$(scripts/dev-db.sh)` first.) The web UI shows a log-in page
until someone logs in (or after the session ends), and a Log out button in its header. Sessions last two weeks; the
session cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` outside `dev`. Writes need the CSRF
token: `GET /api/auth/me` sets the `csrftoken` cookie and a write sends it back as `X-CSRFToken`. Behind a proxy the browser's origin
must match the `Host` the server sees (Caddy passes it through); otherwise list the site in
`DJANGO_CSRF_TRUSTED_ORIGINS` (`https://app.example.org`, comma-separated). Every approval, decision,
answer and overturn is recorded as the logged-in account (H12-3): there is no name to type, and a
`by` a client sends is replaced with the session's username. A second person (a blind screening's
adjudicator, say) logs in as themselves. `adduser` refuses names kept for the agents and the CLI
(`agent`, `auto`, `system`, `…-agent`, `literate-cli`).

Layout: `src/literate/{core,runtime,tools,stages,connectors,ingest,export,api}` (see `docs/SPEC.md` §3),
`tests/` mirrors it. API keys are read from the environment or a git-ignored `.env` (AGENTS.md §5):
`make server`, `make web` and `make eval` source `.env` (plain `KEY=value` lines) as shell, so the file
wins over your shell.
`docs/extending.md` explains how to add a stage, a tool, a runtime or a review type.

## Browser tests (`make e2e`)

`make e2e` walks two whole reviews in Chromium (Playwright, `web/e2e/`), checking the stage status
and the counts a person sees at each checkpoint. The scoping journey goes from a new project through
protocol, upload, screening, answers and report to the downloads. The systematic journey adds a
database export, blind screening with a second person settling disagreements, full text,
appraisal, the synthesis plan and certainty, and checks that the PRISMA 2020 flow and checklist
among the downloads give the same counts as the pages. It starts the Django server as production
runs it (`scripts/e2e_server.py`: a new Postgres database, which it drops at the end unless
`LITERATE_E2E_KEEP_DB=1`, a Celery worker on Redis on a queue of its own, uvicorn, and a files folder in the system's
temporary folder; never your reviews) and the web UI, on ports of their own (18765 and 15273), and
stops both. Postgres and Redis come from Docker as for `make test`, or from `DATABASE_URL` and
`REDIS_URL` when set (CI). No LLM and no network service is called: the server runs with `LITERATE_RUNTIME=fake` and
`LITERATE_FAKE_SCRIPT=web/e2e/script.json`, a list of rules (`stage`, `contains`, `output`) that
give each agent run its output. The fake runtime starts only when `LITERATE_FAKE_SCRIPT` is set, so
a real server cannot run on it by accident. The first run downloads Chromium.

The journeys log in first, as `LITERATE_E2E_USER` with `LITERATE_E2E_PASSWORD` (test-only
defaults in `web/playwright.config.ts`), an account `scripts/e2e_server.py` creates in its new
database.

`make image-e2e` walks the same journeys against the Docker image: it starts a stack made only of
the image built by `make image` (`compose.ci.yaml`) and sets `LITERATE_UI` to its address, so the
pages come from the web UI built into the image and nothing is started from the checkout. The stack
is removed afterwards; `LITERATE_CI_KEEP=1` keeps it after a failed journey, for its logs. `CI_PORT`
(default 18766) is the local port it listens on.

`LITERATE_API` says where the API is when `LITERATE_UI` is not set. Unset, the run starts the API itself;
`LITERATE_API=http://127.0.0.1:9000 make e2e` tests a Django server that is already running at that
address with the two variables above (and that account, made with `adduser`). A failed test leaves a trace in `web/test-results/`
(`npx playwright show-trace <trace.zip>`).

## A review from start to finish

Each checkpoint is drafted (by an agent or a person), then approved by a person; only an approval
advances. Every command takes `--by` (default `$USER`) where a person acts.

1. **project**: `literate new my-review --name "…" --type scoping`, then `approve my-review project`.
2. **scoping**: `run my-review scoping` (optionally `--questions FILE`), `show`, `edit` or `send-back`,
   then `approve`: the protocol is adopted. Before approving, `try-criteria my-review` has the
   filter agent screen up to 10 of your uploaded papers against the draft's criteria, as a trial
   that records no decision, so a criterion that would exclude your own papers shows up first. In
   the web UI it is **Try the criteria on your papers** under the draft on the Scoping page.
3. **gather.upload**: `upload my-review papers/*.pdf`, then `approve`. **Searching is switched off
   by default**: papers come in by upload only, approving the library also closes `gather.search`
   and `gather.snowball` as skipped (a `gather.skipped` event each), and the review goes on to
   `filter`. No database is called anywhere, including Explore's pilot searches. Set
   `LITERATE_SEARCH=on` in the server's environment to turn steps 4 and 5 back on (the deployment
   kit does, `docs/DEPLOY.md`); the library may then be approved empty, and the searches fill it.
4. **gather.search** (`LITERATE_SEARCH=on` only): `run` drafts a query plan with pilot counts and
   the perspectives its queries miss; in the web UI a person edits the keywords and queries and
   adds their own;
   `approve-queries`; `run` again runs the queries in full; `approve` merges the results into the
   library.
5. **gather.snowball** (`LITERATE_SEARCH=on` only): `run` looks up references and citations and the
   agent selects; `approve` adds the selection.
6. **filter**: label the calibration sample (`decide`, one paper or `--file labels.yaml`, with
   `--note` for your own thinking; `show … filter` lists the sample). Or choose it in learning
   rounds: label the first 5 papers of the sample, then `next-round` has the filter agent try up to
   40 unlabelled papers with your guide and picks the 5 it is least sure of for you to label next,
   until 20 are labelled (on the web: the **Learning rounds** panel of the Filter page).
   `draft-guide` has the guide agent turn your decisions, notes and Filter chat into a screening
   guide (rules citing the papers they came from), which the filter agent reads once you
   `adopt-guide` it (on the web: **Your note** on each decision and the **Your screening guide**
   section of the Filter page). Once the sample is labelled, label the 10 **blind check** papers
   `show … filter` names, before the agent screens them: `run` screens the sample and those papers
   first and goes on alone only at Cohen's kappa ≥ 0.7 on them. Below that, choose another round
   (`next-round`, then a fresh check), `accept-check --reason "…"` (reported in the checklist), or
   deciding the rest yourself (on the web: the **Blind check** panel of the Filter page). `run`
   screens the library; `confirm` or `decide` the decisions the bundle says a person must check (or
   `submit filter` after deciding every paper yourself); `approve`. After adopting a new guide, `rescreen` re-screens the agent's own decisions made under
   the older one (never yours; on the web: **Re-screen with guide vN**); the guide agent also learns
   from the decisions you overturned.
7. **review**: `run` answers the calibration sample first; check it with `answer … --verify` or
   `--answer … --quote … --page N`; `run` again for the rest; check failed quotes; `approve`.
8. **synthesis**: `run` drafts the report; `show`; `approve` signs off and writes the exports.
   Set `LITERATE_SYNTHESIS_PER_QUESTION=1` (or `on`) for a more detailed report: one agent call per question,
   then one for the whole review (more calls, so it costs more).
9. `literate export my-review` writes `reports/prisma.json`, `prisma.md`, `references.bib`,
   `papers.csv`, the screening record `screening.csv`, the charting table `charting.csv` and the
   search-strategy appendix `search_strategy.md` (and as a table, `search_strategy.csv`), and the PRISMA-ScR checklist filled from the project
   (`prisma_scr_checklist.md` and `.csv`), the methods section generated from the log (`methods.md`: who decided
   what, agreement, kappa, the agent's recall, models and cost, each number linked to its source file) and the data
   bundle `availability.zip` (the records with a SHA-256 manifest; uploaded PDFs listed by hash only) at any time. In the web UI, the Synthesis view's **Downloads** panel exports, shows and downloads them. On the page the PRISMA flow is drawn as a diagram, `references.bib` is a list of references, a CSV table can be filtered by any text, and **Show the source** shows any of them as written.

The Django server (`make server`) exposes the same operations over HTTP under `/api`
(`docs/architecture.md`, API sections; `docs/port/routes.md` lists every route).

## Using the command line

```
literate new my-review --name "LLM evaluation" --type scoping   # creates projects/my-review
literate show my-review project                                  # the settings bundle
literate approve my-review project --by alex                     # the first approval
literate status my-review                                        # checkpoint, counts, spend
literate run my-review scoping --questions my-questions.txt     # the scoping agent drafts the protocol
literate show my-review scoping                                  # the draft protocol (YAML)
literate edit my-review scoping edited.yaml --by alex            # write the protocol, or replace the draft
literate approve my-review scoping --by alex                     # adopt the protocol
literate amend my-review amended.yaml --reason "why" --by alex # later: amend the adopted protocol
literate chat my-review "what is still missing?"                 # ask; it may propose a command
literate upload my-review papers/*.pdf                           # add PDFs; drives gather.upload
literate import my-review scopus.ris --source Scopus --query "TITLE-ABS-KEY(...)" --date 2026-12-01  # a search you ran
literate show my-review gather.upload                            # the library
literate approve my-review gather.upload --by alex
literate run my-review gather.search                             # the query agent drafts a plan
literate show my-review gather.search                            # queries, totals, seed recall
literate approve-queries my-review --by alex                     # accept the queries...
literate run my-review gather.search                             # ...run them in full
literate approve my-review gather.search --by alex               # approve the results
literate run my-review gather.snowball                           # references and citations; the agent selects
literate show my-review gather.snowball                          # candidates and the selection
literate approve my-review gather.snowball --by alex             # the selection enters the library
literate run my-review filter                                    # the filter agent screens every paper
literate show my-review filter                                   # decisions, unsure first; calibration
literate decide my-review p-1a2b3c include --criterion I1 --reason "fits" --by alex
literate decide my-review --file eval/labels/filter.yaml --by alex   # many labels at once
literate confirm my-review --all --only include --by alex        # accept the agent's includes
literate submit my-review filter --by alex                       # or: people screened every paper
literate approve my-review filter --by alex                      # needs the calibration and checks
literate run my-review review                                    # answers with quotes and pages
literate show my-review review                                   # failed quote checks first
literate answer my-review p-1a2b3c Q2 --verify --by alex        # or --answer … --quote … --page N
literate note my-review p-1a2b3c --text "check table 3" --by alex
literate submit my-review review --by alex                       # or: people answered every paper
literate approve my-review review --by alex                      # needs the calibration and failed quotes checked
literate run my-review synthesis                                 # themes, gaps, contradictions: the report
literate show my-review synthesis                                # the latest report
literate approve my-review synthesis --by alex                   # sign off: the review is done
literate export my-review                                        # prisma, references.bib, papers/screening/charting.csv, search_strategy.md/.csv
literate merge my-review --by alex                               # retry a library merge that failed after an approval
make eval                                                        # the live evaluation (SPEC §6), budget-capped
literate chat my-review                                          # the recent chat
literate send-back my-review scoping --note "add a question on cost" --by alex
literate --json status my-review                                 # one JSON object for scripts
```

Projects live under `./projects` or `$LITERATE_PROJECTS_DIR` (`--projects-dir` overrides both).
Only an approval advances a stage, and only a person can approve: `--by` names you (default `$USER`);
`agent`, `system` and `auto` are refused (`auto` only works under `LITERATE_AUTO_APPROVE=1`, the
eval's mode). `run`, `chat`, `export` and `eval` are listed in `literate --help` and exit with code 3
until their backlog items land. Exit codes: 0 ok, 2 user error (message on stderr), 3 not yet.

## The web UI

`make web` starts the Django server and its worker (`make server`, 127.0.0.1:8001) and the web UI's
dev server, which proxies `/api` to it, together (Vite prints its address, usually
http://localhost:5173); Ctrl-C stops them all. The Django server also serves the built UI itself
(`npm run build` in `web/`, then http://127.0.0.1:8001/), as the image does. Log in (every decision is
recorded under your account), pick or create a project, and approve, send back or edit the
draft of the current checkpoint, run the scoping agent, and use the chat beside it. `make setup`
installs the UI's pinned packages (`npm ci`; Node 22.22+ or 24.15+, which the pinned Vite, Vitest and
jsdom need); `make check` runs its lint, build and tests too.

Each review has its own configuration on the Project page, saved in the project's `config.yaml`:
the runtime and model every agent in the review uses, and the databases searches and citation
lookups may call. The Databases bar under it says how many answered their last test; **Test all** runs a
one-record live search on each, and **Manage…** opens the list to choose them and test one. The CLI reads the same file; `--runtime` and `--model` override it for one run. API
keys stay in the server's `.env`. While searching is switched off (the default, see step 3 above)
the web UI's Gather page shows the Upload step alone, its **Next: screen the papers** approves the
library and moves on to Filter, and the Project page shows no database panel.

**Not sure what to review?** In the scoping chat, say what interests you and press **Explore**: the
agent proposes a few directions, each with a quick search showing roughly how much has been
published and some example papers. **Draft this** turns one into a protocol. A draft also lists
suggested questions and criteria, kept out of the protocol until you **+ Add** them.

**Your own LLM.** The Project page shows whether the review's LLM connection is active; **Change…**
picks the provider (OpenAI, Anthropic, a **Local LLM**, …) and the model, and **Test connection**
asks the provider for its models. A local LLM is any server with an OpenAI-compatible API (Ollama
`http://localhost:11434/v1`, LM Studio `http://localhost:1234/v1`, vLLM, llama.cpp); its calls cost
nothing. The model must be able to call tools (for example llama3.1, qwen2.5, mistral-nemo); for
Ollama the test says so. Server defaults: `LITERATE_LOCAL_BASE_URL`, `LITERATE_LOCAL_MODEL`, and
`LITERATE_LOCAL_API_KEY` if the server wants one (sent only to the default address, never to
an address typed in on the page).

The Gather page runs all three gather steps: upload your PDFs, have the agent draft and pilot-test a
query per database, approve the queries, run them and approve the results, then look up references
and citing papers and approve the agent's selection.
At Upload, **Import a database export** takes the export of a search you ran yourself (RIS, PubMed
`.nbib`, BibTeX or CSV) with the source, the query exactly as run and the date of the search, and
optionally the platform, limits, filters and type of source. Duplicates are merged and counted, and
the imported searches are listed with their counts on the same page.
Click any paper title (in the library, a search run's papers or the snowball candidates) to open
it: uploaded PDFs show in the page with their extracted text, and papers from a database show their
abstract and links to the source, the DOI and any open-access copy.

The Filter page is a screening workbench. The queue on the left lists every paper, what needs you
first (calibration papers you have not labelled, and decisions the review type says you must check),
then unsure, include and exclude; the chips narrow it. The panel shows one paper: its abstract, the
agent's decision, confidence and reason, and its verdict on each criterion. You choose Include,
Exclude or Unsure, tick the criteria the decision rests on and give a reason, or **Agree with the
agent**. On a calibration paper the agent's verdict stays hidden until you have decided (or press
**Show the agent's verdict**), so the calibration measures the agent against your own judgement. The
page shows the agreement and Cohen's κ, and says what still blocks approval. Keys: `j`/`k` next and
previous, `i`/`e`/`u` decide, `a` agree.

In a systematic review the Filter page has two steps, **Title & abstract** and **Full text**. Full
text lists every paper included or left unsure at title and abstract in the same paper table, with
the PRISMA 2020 counts above it: reports sought, not retrieved, assessed, excluded by reason, and the
reports and studies included, and **Run the full-text agent**. Choose a report to see the agent's
decision, its one reason and its checklist, then **Agree with the agent** or decide yourself: an
exclusion names exactly one reason, a protocol criterion or "Other" in words. **Mark not retrieved**
(with a reason) a report you could not get: it is neither assessed nor counted as excluded. **Link
to study** joins the reports of one study (a preprint and its journal version) under a primary
report, so they count once. While full text awaits review, the page lists what still blocks approval.

A systematic review screens **blind** at both steps: the agent's verdict on a paper says "Hidden until
you decide" and appears once your own decision is saved, and there is no **Agree with the agent**.
The **Disagreements** panel lists each paper where your blind decision and the agent's differ
(`unsure` differs from both), with both reasons, and the step's agreement, Cohen's κ, prevalence of
includes and the agent's recall. An adjudicator, you or a second named person, settles each one with
a reason. If approval is refused, the panel says why: papers without your blind decision, or
disagreements not yet settled.

The Review page is the answer grid: a row per included paper, a column per question, each cell the
answer that stands, its quote check (Exact, Close match, Wrong page, Not found) and who checked it.
Cells that need you are outlined, and failed quote checks come first. Open a cell to see the
evidence: the paper's own text at the cited page with the quote highlighted (or the page next to it,
said so, or a note that it cannot be found), and the PDF at that page. **Verify** accepts the agent's
answer; **Correct** takes your answer (from the listed categories, yes/no, a number or text), a
quote and a page, and **Use selected text as the quote** fills them from what you select in the
page; **Not reported** says the paper does not answer it. Each paper has a note. On a calibration
paper the agent's answers stay hidden until you have answered (or press **Show the agent's
answer**). Keys in the panel: `j`/`k` next and previous answer that needs you, `v` verify, `Esc`
close.
