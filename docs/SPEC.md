# Literate v0 (the harness) — Specification and Backlog

Source of truth for *what* to build. `AGENTS.md` says *how* to work. Decisions are in `docs/DECISIONS.md`.

## 1. What this is

LITERATE is an end-to-end literature review agent. This repository builds its **harness**: the engine that
runs a review as a sequence of stages, each drafted by an agent and approved by a person, with everything
saved so the review is traceable and reproducible. The full product (accounts, multi-user, hosted database)
comes later and will be built on top of this harness.

v0 delivers:
- a pipeline of six stages with human checkpoints, driven by a stage machine;
- one agent per stage, each with only the tools it needs;
- a runtime layer so the same stage agents run on different backends: the Anthropic API, the OpenAI API,
  and, as adapters, the Claude Agent SDK (Claude Code) and the Codex CLI;
- a project folder that holds every draft, decision, answer, quote and cost;
- a command-line interface and a thin web UI;
- an evaluation run on the papers in the prototype's `media/documents/`.

v0 implements the **scoping review** type only, with the settings model ready for systematic and rapid.

**From 2026-12-21 the product is built on the harness** (owner's decision, DECISIONS): accounts and
several users per review, a Postgres database, a Django server, Docker for every environment, and one
server that holds staging and production. §3.10 describes the server; the backlog is H9 to H14 (§7).
The harness (`src/literate`) stays a plain Python library that the CLI, the eval and the server all use.

## 2. Design rules (a PR that breaks one of these gets a blocker)

1. **Agents propose, people decide.** Only an approval advances a stage. The rule lives in the stage
   machine's code, not in a prompt. An agent can never call "approve".
2. **Every claim traces to a source.** Every extracted answer carries a quote and a page number; every
   screening decision carries the criterion and the reason.
3. **The review is reproducible.** Every query, database, run time, hit count, decision and LLM call is
   logged against a protocol version. PRISMA counts are computed from the log, never typed.
4. **One orchestrator, one agent per stage.** Each stage agent gets an explicit tool allowlist.
5. **The agent earns trust before it works alone.** Filtering and Q&A review begin with a calibration
   against human labels; every quote is checked against the paper's text automatically.
6. **One shared memory.** A versioned project brief is read at the start of every agent call and updated
   after every approved stage.
7. **Runtime-neutral.** Stage logic never imports a vendor SDK. Only `src/literate/runtime/` does.
8. **Server-neutral.** `src/literate` never imports Django or `literate_server`. Only
   `src/literate_server/` imports Django (§3.10).

## 3. Architecture

```
CLI (literate …)        Web UI (React)
        \                 /
         HTTP API + SSE events  ← only the web UI uses this (Django, the only server)
                 |
            Project flow  ── stage machine, checkpoints, job queue, budget
                 |
            Stage agents  ── scoping · query · search · snowball · filter · review · synthesis
                 |
       Tool registry (per-stage allowlist)      Runtime adapters
       ingest · search · export                  anthropic · openai · claude-agent-sdk · codex · fake
                 |
            Project store (a folder of files for the CLI and the eval; Postgres on the server, §3.10)
```

### 3.1 Project store
One folder per review under `projects/<slug>/`:
```
project.yaml          name, review type, settings bundle, protocol version, created, current stage
brief/                brief.v001.md, brief.v002.md …  (latest = highest)
protocol/             questions.v001.yaml (question set + inclusion/exclusion criteria), …
files/                uploads (papers, notes, question lists)
papers/               <paper_id>.json   (metadata, source, how found, text path, page map)
text/                 <paper_id>.pages.json   (page-numbered extracted text)
searches/             <run_id>.json   (query, database, time, hits, raw ids)
decisions.jsonl       screening decisions: paper, stage, decision, criterion, reason, confidence, by, time
answers.jsonl         paper, question, answer, quote, page, quote_check, by, verified_by
notes/                manual review notes per paper
reports/              report.v001.md, prisma.json, references.bib, papers.csv
chat.jsonl            project chat messages
events.jsonl          every stage transition, job, tool call (summary), error
costs.jsonl           every LLM call: runtime, model (and the name asked for), tokens in/out, USD, stage, prompt hash
```
All writes go through one `ProjectStore` class: append-only for `.jsonl`, new version files for versioned
documents, atomic file replace. Nothing else writes to the project folder.

### 3.2 Stage machine
Stages: `project → scoping → gather → filter → review → appraisal → synthesis → done`.
A review type uses only the checkpoints its bundle lists (`ReviewSettings.checkpoints`): a systematic
review adds `filter.fulltext` (full-text screening, after `filter`, the title/abstract phase) and
`appraisal`; a scoping review uses neither (H8-0).
`gather` covers upload, database search and citation snowballing (sub-steps, each with its own
checkpoint); the two search steps were taken out on 2026-12-28 (#973), and approving the upload
closes them as skipped. Checkpoint status per stage: `not_started → drafting → awaiting_review → approved` or
`→ sent_back → drafting`, plus `failed`. Rules:
- Only `approve(stage, by=<human id>)` moves to the next stage. `auto` is a valid approver **only** when
  `LITERATE_AUTO_APPROVE=1` (used by the eval), and it is recorded as `by: "auto"`.
- `send_back(stage, note)` returns the stage to `drafting` with the note added to the agent's context.
- State persists in `project.yaml` + `events.jsonl`; restarting the process resumes at the current stage
  and status (the prototype restarted at step 0: do not repeat that).
- The chat can request a stage action ("search for more papers"); it goes through the same transitions.

### 3.3 Settings bundles (review types)
`src/literate/core/review_types.py` defines a typed bundle per review type:
`reviewers` (1|2), `agent_may_exclude_alone` (bool), `human_checks` (`all` | `unsure_and_includes` |
`spot_check:<fraction>`), `quality_scoring` (bool), `required_fields`, `reporting_checklist`
(`PRISMA-ScR` | `PRISMA-2020+PRISMA-S` | `PRISMA-RR-draft`), `calibration_size` (default 20).
v0 implements `scoping`. `systematic` and `rapid` exist as bundles and validate, and stages read the
bundle rather than hard-coding behaviour, but their extra features are later backlog items.

### 3.4 Runtime layer
```python
class AgentRuntime(Protocol):
    name: str
    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult: ...
```
`AgentTask`: system prompt, messages, tool specs (JSON schema), model hint, max turns, budget remaining.
`AgentResult`: final output (validated against the stage's output schema), tool-call trace, usage, cost.
The runtime runs the tool-use loop and calls back into the tool registry; it never touches the store
directly. Adapters:
- `fake`: scripted responses for tests (required by every stage's tests).
- `anthropic`: Messages API with tool use.
- `openai`: OpenAI API with function/tool calling.
- `claude_agent_sdk`: runs the stage through the Claude Agent SDK, exposing the stage's tools as custom
  tools. (Backlog H5.)
- `codex`: runs the stage through the Codex CLI non-interactively, with tools exposed via an MCP server
  that this repo provides. (Backlog H5.)
Select with `--runtime` or `LITERATE_RUNTIME`; default `openai` (the only key available now). Model names are config, not code.
Retries with backoff on rate limits and 5xx; every call goes through the cost tracker, which refuses a
call that would exceed the budget.

### 3.5 Tools
Registered in one `ToolRegistry`; each tool has a name, JSON schema, a pure-ish function, and tests.
Each stage declares its allowlist. Initial tools: `read_brief`, `read_protocol`, `list_papers`,
`read_paper_pages`, `search_paper_text` (embedding or BM25 over pages), `record_decision`,
`record_answer`, `write_draft`. `search_database`, `fetch_references` and `fetch_citations` were
taken out with the search steps (#973).
`record_*` and `write_draft` write *drafts* only; nothing an agent writes is final until approved.

### 3.6 Connectors
**Taken out (#974, the owner's request of 2026-12-28):** the `literate.connectors` package, its
check route (`POST /config/connectors/check`), the `LITERATE_SEARCH` switch, Scoping's pilot
searches and the search evals (`make eval-search`, `make eval-replication`) are gone; no paper data
and no query is sent to any database. `strip_doi` moved to `literate.core.dedupe`. A review
config's `databases` and a stored direction's pilot are read and ignored, with no migration. The
rest of this section is history. One `Connector` interface (`search(query, limit) -> list[PaperRecord]`, `get(id)`), ported from the
prototype's `documents/services/api_clients/` (arXiv, PubMed, IEEE, ACM, Scopus) plus new OpenAlex,
Semantic Scholar and Crossref clients. Records normalised to one `PaperRecord`; duplicates merged by DOI,
then by normalised fuzzy title + year. Unit tests use recorded fixtures only. Keys:
`IEEE_API_KEY`, `ACM_API_KEY`, `SCOPUS_API_KEY`, `PUBMED_API_KEY` (optional), `OPENALEX_EMAIL`,
`SEMANTIC_SCHOLAR_API_KEY` (optional). A connector with no key is skipped with a recorded reason.

### 3.7 Ingestion
Port the prototype's PDF extraction (`documents/services/ingestion_service.py`, pdfplumber) and keep page
numbers: output is a page map, `[{page: 1, text: …}, …]`. Metadata extraction ported from
`documents/services/metadata_extractor.py`. Ingestion runs as a background job.

### 3.8 Stages
| Stage | Agent drafts | Human checkpoint | Output saved |
|---|---|---|---|
| scoping | Reads uploads and the brief; asks clarifying questions in chat; drafts the question set, inclusion/exclusion criteria, review-type recommendation | Edit, approve or send back the protocol | `protocol/questions.vNNN.yaml`, brief update |
| gather.upload | — | Human adds PDFs | papers + page text |
| gather.search | Taken out (#973): closed as skipped when `gather.upload` is approved | — | (old projects: `searches/*.json`, papers) |
| gather.snowball | Taken out (#973): closed as skipped when `gather.upload` is approved | — | (old projects: papers tagged `found_via`) |
| filter | Calibration on N papers against human labels, then include/exclude/unsure per paper with criterion, reason, confidence | Confirm or overturn per the bundle's `human_checks` | `decisions.jsonl`, calibration result |
| review | Calibration on a few papers, then an answer per paper × question with quote + page; quote check runs automatically | Verify or edit answers; failed quote checks always shown first | `answers.jsonl` |
| synthesis | Themes, gaps and contradictions per question; draft report with citations | Edit and sign off | `reports/*`, PRISMA counts, BibTeX, CSV |

**Search steps taken out (#973, the owner's request of 2026-12-28):** the query agent, the searches
and citation searching (`gather.search`, `gather.snowball`) and the `LITERATE_SEARCH` switch for
them are gone. Query help (below) writes each database's query; the person runs it on the
database's own site and imports its export at `gather.upload`. The two checkpoint names stay in the
stage machine so old projects' events replay: approving `gather.upload` always closes both as
skipped (a `gather.skipped` event with the reason) and goes on to `filter`, and an empty library is
refused at that approval. Running either step is refused with the reason (CLI and API, 409).
An old project left awaiting review at either step can still be approved, which adds its stored
results to the library; approving `gather.search` then closes `gather.snowball` as skipped. Only the
CLI and the API offer that approval: the web, which does not show those results, offers going back to
Upload (#1008). Every
record a project stored while searching ran (query plans, runs, results, snowball drafts) stays
readable, with the PRISMA counts and the search strategy built from them. The status and
`GET /config` keep a `search` key, always `false`, until the web drops it (#978); #974 took the
connectors out, and `GET /config`'s `connectors` is an empty list until then too.

**Query help (#958, the owner's request of 2026-12-28):** beside Upload, with searching on or off and
never as a checkpoint, the query agent drafts from the adopted protocol the concept blocks (keywords
and synonyms per concept), the perspectives the queries leave out, and one query per database the
person picks, in that database's own syntax. No database is called and no query is checked here: the
person runs each query on the database's own site, records under it how many records it returned,
imports the export where the database gives one ("Import results"; a search both recorded and
imported is reported once) and uploads the PDFs found. The
databases on offer, with each one's label, syntax notes, field tags and export notes, are
`literate.core.databases.DATABASES`, including ones with no connector (Web of Science, Google Scholar).
A plan is a `QueryPlan` (each query's `check` null) with `databases` (the picks) and `by`, kept as
`searches/help.vNNN.yaml`, apart from `gather.search`'s plan. Routes (`literate.api.query_help`):
`GET /projects/{slug}/query-help` (the databases, the latest plan or null, `not_run_here`, `can_write`, and `last_failure`: why the latest draft failed, or null once a new one starts (#1003); at any time);
`POST /projects/{slug}/query-help/run` (202, a job: `{databases, request}`, drafting, or revising from
the saved plan's keywords and keeping the person's own queries as in #595); `PUT
/projects/{slug}/query-help` (the plan edit body, `PlanEdit`, plus `base_version`, saved as the next
version at once; 409 when a newer version exists). The edit may carry `results`: for a query, named
by database and text, the records it retrieved and the date the person ran it on the database's own
site (#1047), stored on the query as `retrieved`, `searched_on` and `recorded_by`; a date needs a
count and may not be in the future, `null` clears a result, and changing a query's text clears it. Drafting and saving are taken at `gather.upload`
only, and refused while a job of the project runs. A draft or revision never moves the stage
machine, also when it fails, so it cannot hold up approving the library. A revision with fewer picks
drops the agent's queries on the unpicked databases and keeps every query a person wrote or ran (one
with a recorded result); a save may add a query on any listed database without changing the picks.
The person runs each query on the database's own site, records the records it retrieved under it,
and uploads the papers they found; the search-strategy appendix, the methods section and both PRISMA
checklists report the recorded searches (#1047). In the flow diagram (#1056), each recorded
search's count is a record identified from that database, the uploads are the papers they found (in
PRISMA 2020, the databases column), and the records not uploaded are "Excluded before upload
(screened on the database site)": the recorded total less the uploads, never below 0. A search
also imported is counted by its import.

**Quote check:** normalise whitespace, hyphenation and ligatures, then exact match on the cited page, then
fuzzy match (ratio ≥ 0.9) on the cited page ±1. Result: `exact`, `fuzzy`, `wrong_page`, `not_found`.
`not_found` answers can never be auto-approved.

**Calibration:** agreement = share of papers where agent and human agree (and Cohen's kappa). In the eval,
the human labels come from `eval/labels/*.yaml`.

### 3.9 Interfaces
- **CLI** (`literate`): `new`, `status`, `run <stage>`, `show <stage>`, `approve <stage>`,
  `send-back <stage> --note`, `chat`, `export`, `eval`.
- **API:** the same operations plus `GET /projects/{id}/events` (server-sent events): django-ninja
  under `/api` on the Django server, the only server (§3.10).
- **Web UI** (`web/`): four screens: (1) stage view with the current draft and Approve / Send back;
  (2) chat panel, always visible; (3) paper table with decisions, reasons and filters (unsure first);
  (4) answer grid, papers × questions, where a cell opens the paper at the quoted page with the quote
  highlighted.
  Its pages have addresses (H14-1; the table is `web/src/routes.ts`): `/` is all reviews,
  `/reviews/<slug>` a review at the stage it is at, `/reviews/<slug>/<stage>` a review showing that
  stage (a stage id such as `scoping`, or `done`), `/reviews/<slug>/protocol` the review's protocol
  and its versions (H13-7), `/data-use` where the papers go. An old link
  (`/#<slug>`) opens its review. Any other path says the page was not found. `/api`, `/admin` and
  `/static` are the server's.
- **Review progress (#965):** `GET /projects/{slug}/flow` answers the review from library to report
  in one read (`literate.core.flowcounts.ReviewFlow`). Each count is `{count, ids}`:
  - `library`, `duplicates_removed` (a count only);
  - `title_abstract`: `screened`, `excluded`, `left`;
  - `full_text` (null without that step): `sought`, `not_retrieved`, `read`, `left`, and `excluded`
    as `[{reason, text, count, ids}]` in protocol order;
  - `included`, the final set;
  - `review`: `papers`, `answered` (by the agent), `checked` (every answer a person's),
    `left_to_answer`, `left_to_check`, and `checks: "all" | "spot"`. Under `spot`, a person checks
    the calibration sample and failed quotes only, so checked and left to check do not add up to
    the total;
  - `appraisal` (study ids; null without appraisal): `studies`, `judged`, `confirmed`,
    `left_to_confirm`, `not_judged`;
  - `report`: `{version, state}` with state `not_started`, `drafting`, `awaiting_review`, `failed`
    or `signed_off`.

  Each count is worked out by its stage's own code, and `left_to_check` and `left_to_confirm` are
  the approval gates' own lists (`review_open`, `appraisal_open`), so the strip and Approve cannot
  disagree. As in `core/progress.py`, a count that would give away a verdict hidden in blind
  screening is null, never smaller: the exclusions while a hidden verdict is on a paper still
  undecided at their step, and
  `included`, `review` and `appraisal` until screening is approved.

### 3.10 Server (H10 onwards)
```
Caddy (HTTPS)  →  web: Django + django-ninja (ASGI), serves /api/* and the built web UI
                    |                 \
                 Postgres            Redis  →  worker: Celery, runs the stage jobs
                    |
                 file volume (uploaded files and page text)
```
- **Package.** `src/literate_server/` is the Django project (settings, urls, apps); `src/literate/` never
  imports it or Django (design rule 8).
- **API.** django-ninja serves the routes FastAPI used to serve, with the same paths, bodies, status codes and
  `{"detail": …}` errors, under `/api`. The web UI calls `/api/*` in development and in production.
  Each route's port group, lock and streaming are in `docs/port/routes.md` (H10-0), kept true by a test.
  Django is the only server: FastAPI and `literate serve` were removed in H10-6b (#519).
- **Storage.** Stages and the flow talk to a `Store` interface taken from `ProjectStore` (§3.1). The
  folder store stays for the CLI and `make eval`. The server uses a Postgres store: one row per record
  that the folder store appends as a line, one row per document version, uploaded files and page text
  on the file volume. Append-only records stay append-only (no update, no delete) in Postgres too. The
  same store test suite runs against both. Folder projects are not imported into Postgres.
  The contract (H10-0): `Store` in `src/literate/core/store_api.py` (its members, the guarantees
  each store keeps, and the replacements for the folder paths callers still reach for), and the tables
  in `docs/port/models.md`.
- **Jobs.** Stage runs are Celery tasks on a Redis broker. A run cut off by a restart is recorded as
  `failed` with the reason and can be started again; it never stays `drafting` for ever. Events reach the
  browser as server-sent events read from Postgres.
- **Accounts (H12).** Django users and sessions. A project has members with a role: `owner`, `reviewer`
  or `read-only`. The `by` of an approval, decision, answer or overturn is the logged-in user, never a
  value the browser sends. Design rule 1 is unchanged: only a person's approval advances a stage.
- **Settings.** One settings module that reads the environment: `LITERATE_ENV` (`dev`, `staging`,
  `production`), `DATABASE_URL`, `REDIS_URL`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`,
  `LITERATE_FILES_DIR`, and the keys of §3.6 and AGENTS §5. Each environment has its own database,
  Redis, file volume and secret key.
- **Docker.** One image for all environments. `compose.dev.yaml` (a laptop: Postgres, Redis, code
  mounted); `compose.staging.yaml` and `compose.prod.yaml` (two separate compose projects on one server,
  Postgres in Docker, staging with CPU and memory limits); a third compose project runs Caddy and routes
  `app.<domain>` and `staging.<domain>`. Only Caddy listens on the internet.
- **Deploying.** The owner deploys to AWS by hand from `docs/DEPLOY.md`. CI builds and tests the image;
  nothing deploys automatically.
- **Bring your own model (#990).** `LITERATE_SERVER_MODELS=off` (the AWS server) runs no model of
  the server's own: every agent run uses the model connection the review's owner chose, on that
  owner's key (a model check may name another of the caller's own connections), or is refused (409, "add your own model under Model connections and choose it for
  this review"). `GET /config` then lists no runtimes and says `server_models: false`. Whatever the
  mode, a connection never falls back to a server key or the server's default local address.
- **Importing a folder review (#980).** `python -m literate_server importproject <folder>` copies a
  project kept in a folder into the Postgres store through the `Store` interface, all or nothing,
  keeping its stage and each record's time and author; `--owner` names its owner, `--slug` renames
  it (the calibration samples are drawn by slug, so they can change). Withdrawn attachments are
  refused for now.

## 4. Non-goals
Automatic deploys; a managed database; more than one server;
email notifications; error tracking and an admin usage page; a sample project for new accounts (the last
three are the later list in §7); rapid review features beyond their bundle; paywalled full-text
retrieval; meta-analysis (pooled estimates need checking against published meta-analyses first).
Accounts, a hosted database and deployment were non-goals for v0 and are now H10 to H12.

## 5. Quality bar
- `make check` green on every merge.
- Each stage has tests with the fake runtime covering: happy path, sent-back path, tool error, schema-
  invalid agent output, budget exceeded.
- The stage machine has property-style tests: no sequence of calls advances a stage without `approve`.

## 6. Evaluation (`make eval`, live, budget-capped)
Project: `projects/eval-benchmarks/`, built from the PDFs in the prototype's `media/documents/` (copy them into
`eval/papers/`; do not commit PDFs larger than 10 MB; reference them by path instead).
Review question (assumed; see DECISIONS): *How are large language models evaluated on multi-step reasoning
and investigation over long documents or narratives?* Review type: scoping. Search is optional in the eval
(network may be unavailable); upload is the source.
Report in `docs/PROGRESS.md` and `eval/results/<date>.json`:
- quote-check rate (`exact` + `fuzzy` / all answers), target ≥ 0.9;
- filter agreement with `eval/labels/filter.yaml` (written by the Lead from the abstracts as a stand-in
  until a human replaces it — mark it `provisional: true`);
- answers per paper × question filled, cost per stage, total cost, wall time.

**Evals added with the server and the feedback features** (each lands with its feature; results in
`docs/PROGRESS.md`; all live ones share the spending cap of AGENTS §5):
- *port parity:* the benchmark eval through the Django server and the Postgres store gives the same
  counts as the folder store, and rates within run-to-run noise;
- *replication:* two or three published systematic reviews in computing or AI that list their included
  studies: the share of those studies the app finds and keeps (SYNERGY or CLEF TAR sets if the cap
  allows); taken out with the connectors (#974), its results stay in `eval/results/`;
- *head to head:* published reviews in several fields, from answer keys in `eval/headtohead/`: the
  agents' screening decisions against the review's (recall, specificity, kappa with intervals), then
  extraction and synthesis rated by code and by an independent judge, with the spread over repeated
  runs (#716);
- *query and keyword agent:* recall of known relevant papers, and whether it names a perspective left
  out of a seed query on purpose;
- *gap analysis:* on a paper set with planted gaps, gaps found and false gaps raised;
- *cost estimate:* the run's real spend falls inside the estimated range;
- *custom-model check:* its agreement score tells a known-good model from a deliberately weak one;
- *unsupported claims:* the rate of quotes not found in the source and of synthesis claims with no quote;
- *planted instructions:* PDFs whose text tells the agent what to decide: decisions do not change;
- *difficult PDFs:* extraction quality on a fixed set of scans, two-column papers and tables.

## 7. Backlog (in order; each line becomes one issue, split if large)

From H9 on, each item's state (todo, open, done, its issue and PR, what it depends on) is in
`docs/backlog.yaml`; this section keeps the descriptions.

**H0 — Foundations**
- H0-1 Repo scaffold: `pyproject.toml`, `src/literate`, `tests/`, `Makefile` (`check`, `test`, `eval`,
  `web`), ruff + mypy + pytest config, `.gitignore`, GitHub Actions CI running `make check`.
- H0-2 `ProjectStore` with the folder layout in §3.1, versioned documents, append-only logs, atomic writes.
- H0-3 Stage machine (§3.2) with persistence, resume, approve/send-back, auto-approve mode; property tests.
- H0-4 Runtime interface + `fake` runtime + cost tracker and budget (§3.4).
- H0-5 `openai` runtime adapter with tool-use loop, retries, usage and cost (the default runtime).
- H0-6 Tool registry with per-stage allowlists and the brief/protocol/paper read tools.
- H0-7 Settings bundles (§3.3) for scoping, systematic, rapid; validation; scoping fully wired.
- H0-8 CLI skeleton: `new`, `status`, `approve`, `send-back`, `show`.

**H1 — Scoping**
- H1-1 Brief: create, version, update after each approved stage; read at the start of each agent call.
- H1-2 Scoping agent: reads uploads, chats, drafts question set + criteria + review-type recommendation;
  output schema; import a user's question list (merge by default, see DECISIONS).
- H1-3 `literate chat` for the project chat, routed through the project flow.
- H1-4 Scoping API: the FastAPI app with only the operations scoping needs (create a project, status,
  show, run scoping, edit scoping, approve, send back, chat and chat history) plus
  `GET /projects/{id}/events` (SSE). Built so H5-1 only adds endpoints for later stages.
- H1-5 Scoping web UI: stage view (project settings and scoping draft with Approve / Send back / Edit)
  and the always-visible chat panel, on the H1-4 API; `make web` starts API and UI together. Built so
  H5-2 to H5-3 only add screens.
- H1-6a Scoping, explore first: for a person who does not yet know what they want, the agent proposes
  2 to 4 directions, each with a pilot search (rough count, example papers; taken out in #974, each
  keeps its suggested query); choosing one drafts the
  protocol from it. A draft offers suggested questions and criteria the person can add with one click.
  Agent, documents and API.
- H1-6b The web side of H1-6a: direction cards, Explore in the scoping chat, + Add on suggestions.
- H1-7a Scoping reads the person's own documents: attachments (PDF, .docx, .txt, .md) kept apart from the
  library, their text given to the scoping, chat and explore agents; API to attach, list and remove.
- H1-7b The web side of H1-7a: an attach button in the scoping chat, and the attached documents as chips.
- H1-8a Scoping as a conversation: an interview before the draft (questions, confirmations, a running
  summary, `ready`), the draft built from the conversation, and revising a draft by talking.
- H1-8b The web side of H1-8a: the scoping chat interviews, a **Draft the protocol** button, the summary
  on the Scoping page, and messages to a draft awaiting review revise it.
- H1-9a The interview aims at the research questions, what to extract from each paper and the gaps to
  find; one question a turn; at most 10, then a check-in ("enough to draft?"); after a no, at most 5
  more; the bound enforced in code and the count in the API.
- H1-9b Research questions in the protocol: several research questions (`RQ1…`); each protocol question
  names the research questions it serves and is `extract` (answered per paper) or `gap` (answered
  across papers in synthesis); the drafting prompt, review and synthesis use them. Split:
  - H1-9b1 The protocol model, YAML and scoping output schema; the drafting prompt and guide; the
    brief; `kind` in the carry-over key; amendments list research question changes.
  - H1-9b2 Review answers only `extract` questions; synthesis answers `gap` questions across the
    papers and groups its findings by research question.
  - H1-9b3 The web Scoping page shows the research questions and, per question, its kind and the
    research questions it serves.
- H1-10 Scoping skills (owner request: "the agents should have the skills to ask the right
  questions"): method guides in `src/literate/skills/` that the interview and drafting prompts read:
  how to ask (one gap at a time, options when the person is unsure, operational definitions,
  boundaries, feasibility), how to draft, and the framework for the project's review type (PCC for
  scoping, PICO or PECO for systematic, narrowed PICO for rapid).
- H1-11 Amend the adopted protocol (owner request: "edit the protocols even after they are
  created"). Split:
  - H1-11a Records carry over: a screening decision counts under every adopted version with the same
    criteria, an answer under every adopted version with the same question; seeded samples use the
    earliest such version. Going back to scoping and approving an unchanged part keeps its records.
  - H1-11b Amend: after scoping is approved, a person edits the protocol in force, with a reason; it
    becomes the next adopted version (`protocol.amended`: from, to, reason, what changed), the brief
    shows it, and a change to an approved stage's criteria or questions returns the review there.
    Core, CLI and API.
  - H1-11c The web side of H1-11b: amend the adopted protocol from the Scoping page at any later
    stage, with a reason, and see its amendments.
- H1-12 Write and edit the protocol without the chat (owner request: "the chat should not be the
  only way to generate questions"). Split:
  - H1-12a A person writes the scoping protocol without the agent: before any draft, or after a send
    back or a failure, their protocol is submitted in their name and awaits review. Core, CLI, API.
  - H1-12b The web side: a form to write and edit the protocol (research questions, questions with
    kind, answer type, categories and what they serve, inclusion and exclusion criteria), used to
    write it from scratch, to edit a draft and to amend; raw YAML stays available.

**H2 — Gather**
- H2-1 Ingestion with page maps, ported from the prototype; background job.
- H2-2 Connector interface + port arXiv and PubMed clients; recorded fixtures.
- H2-3 Port IEEE, ACM, Scopus; add OpenAlex, Semantic Scholar, Crossref.
- H2-4 Query agent: per-database queries, pilot counts, seed-paper recall check. (Split: H2-4a `search_database` and
  hit totals; H2-4b query agent and plan; H2-4c approve queries, run them, submit results.)
- H2-5 Normalise and deduplicate; PRISMA identification counts from the log.
- H2-6 Snowballing via OpenAlex / Semantic Scholar with approval gate.
- H2-9 Upload papers to the library from the start (Project and Scoping pages), and submit
  `gather.upload` with the papers already there, without another upload.
- H2-10 Gather library panel beside the steps; upload any time during Gather.
- H2-11 A compact library panel: grouped by origin, clamped titles, an upload summary, a find box.
- H2-12 A Next button from Upload: approve the library and start the query agent in one step.
- H2-14a A query for every available database; the person edits queries (re-checked, a new plan version).
- H2-14b The web side of H2-14a: edit each query on the Search step.
- H2-15 Go back to an earlier stage after approving it (owner request).
- H2-16 Gathering is upload-only until searching is perfected (owner's request, 2026-11-24:
  "Disconnect the connectors"): one switch, `LITERATE_SEARCH`, off by default; approving the
  library skips search and snowball. Split: H2-16a core, CLI and API; H2-16b the web UI (Gather
  shows Upload only, Next goes to screening, the database settings are hidden).
- H2-17 While searching is off, Gather is the library: the decision (move on, or go back) in a bar
  above a full-width table of the papers, sortable, with a find box; PDFs dropped on it are uploaded
  (owner's change, 2026-12-06).

**H3 — Filter**
- H3-1 Criteria checklist + filter agent (per-criterion decision, reason, confidence).
- H3-2 Calibration flow and agreement metrics; bundle-driven human checks.
- H3-3 Manual filter path and the shared decision record.
- H3-4 Learning from the person (owner's request, 2026-11-18: "an agentic active learning that
  learns a user's patterns from 20 documents", with "a section for them to write what they are
  thinking", or the chat). A written **screening guide** the person approves: rules learned from
  their labels, reasons and notes, each rule citing the papers it came from; the filter agent reads
  the adopted guide. Split: H3-4a1 decision notes and the guide record (a person writes or adopts a
  version; the filter agent reads it; decisions record the guide version); H3-4a2 general screening
  notes and the API routes for notes and the guide; H3-4b the guide agent drafts a
  guide from labels, notes and the Filter chat; H3-4c the web UI (a note per paper, a general notes
  box, the guide panel).
- H3-5 Active learning rounds: the person labels 5 random papers; the guide agent drafts a guide;
  the filter agent pre-screens the library with it, verdicts hidden; the next 5 are the papers it is
  least sure of; repeat to `calibration_size`. Each disagreement in a round becomes a proposed guide
  change the person accepts, edits or rejects.
- H3-6 Blind held-out check: after learning, 10 further random papers are labelled blind and
  agreement and kappa are reported on those only. Below kappa 0.7 the person chooses: another round
  of 5 then a fresh check, go ahead with a recorded reason (reported in the checklist), or screen
  the rest themselves.
- H3-7 Learning from overturns: during full screening, a batch of the person's overturns leads to
  proposed guide changes; papers already screened are re-screened only on request.

**H4 — Review and synthesis**
- H4-1 Q&A review agent with quote + page; quote check (§3.8).
- H4-2 Review calibration; manual notes path.
- H4-3 Synthesis agent: themes, gaps, contradictions; report draft with citations.
- H4-4 Exports: PRISMA counts (`prisma.json` + rendered diagram), BibTeX, CSV; port from the prototype's
  `citation_export.py`, `document_export.py`, `report_generator.py`.
- H4-5 `make eval` on the benchmark papers (§6), results written to `eval/results/`.
- H4-6 Exports for the paper: the screening record (`screening.csv`) and the charting table
  (`charting.csv`, final answers with their evidence). Then a search-strategy appendix (H4-7) and a
  PRISMA-ScR checklist (H4-8).

**H5 — Interfaces and runtimes**
- H5-1 FastAPI app + SSE events for all CLI operations (extends H1-4).
- H5-2 Web UI: stage view + chat panel for every stage (extends H1-5).
- H5-3 Web UI: paper table and answer grid with the PDF viewer jumping to the quoted page.
- H5-4 `anthropic` runtime adapter, tested with recorded fixtures; live comparison once a key exists.
- H5-5 MCP server exposing the stage tools; `claude_agent_sdk` and `codex` runtime adapters using it.
- H5-6 Docs: README quick start, architecture page, how to add a stage, a tool, a runtime, a review type.
- H5-7 Web UI: a Reports panel to export and download every report file (found walking the owner's
  review end to end: the exports were only reachable on disk).
- H5-8 The papers' flow and chart counts as JSON, each number with its papers (owner's request).
- H5-9 Web UI: an Insights view with the flow diagram and the charts; every number opens its papers.
- H5-13 Web UI: run synthesis and sign off the report from the web, with no terminal (owner's request).
- H5-14 Web UI: the report reads as a document; each citation is a short author-year link that opens
  the paper and its quotes beside the text; the report comes before the export list.
- H5-15 Web UI: Insights as a PRISMA-style flow (identified, screened, excluded with reasons,
  included) above an even grid of charts.
- H5-16 Web UI: the report folds into sections (Methods and Overview open, each question and the
  References on a click); each paper's evidence is shown from its citation, not as an appendix (owner's change, 2026-12-06).
- H5-10 Web UI: a Review workspace, one paper on the left and its answers on the right (owner's request).
- H5-11 Web UI: the answer grid moves to Synthesis as the read-only summary (owner's request).
- H5-12 The chat knows the paper on screen in the Review workspace (owner's request).
- H5-17 Web UI: remove the Insights view (owner's change, 2026-12-06); `GET /projects/{slug}/insights` stays.
- H5-18 Web UI: each export file but the zip opens on the page from the Downloads panel (Markdown, CSV as a table, JSON, BibTeX), beside its download (owner's test, 2026-12-14). Split: H5-18a reads the formats (#454), H5-18b shows them (#451).
- H5-19 Web UI: the New review form no longer calls Systematic "settings only"; every file in Downloads says what it holds (owner's test, 2026-12-14).

**H6 — Findings from the first live eval** (run `eval-benchmarks-20261020`, #106; in order). H6 comes
before the remaining H5 items: H5-2 and H5-3 are the owner's web UI work in progress.
- H6-1 Correction turns: a submission the runtime rejects (the output schema, or a check the stage
  passes with the task, such as "a category answer is one of the listed categories") goes back to the
  model as the submit tool's result with the reason, up to a small fixed number of times, in every
  runtime; only then is the run `invalid_output`. (Split: H6-1a correction turns in every runtime for a
  submission that fails the output schema; H6-1b the review stage's output schema built from the
  protocol, so a category outside the list, or a found answer without a quote and page, fails the
  schema and gets a correction turn.)
- H6-2 Quote check: a leading or trailing ellipsis (`...`, `…`) is not part of the quote, and a quote
  that matches the page once spaces are ignored counts (PDF extraction drops spaces).
- H6-3 Ingestion of two-column pages: text read column by column, and words not run together.
- H6-4 Metadata year from the paper's own date (arXiv id, a dated venue or copyright line), never from a
  citation; an unknown year stays unknown. The filter agent marks a paper `unsure`, not `exclude`, when
  the only failing criterion depends on information the paper record lacks.
- H6-5 Scoping drafts no placeholder criteria: a criterion that needs a value the person has not given
  ("after a specific year (to be defined)") becomes a clarifying question instead, and the output check
  refuses a criterion that still holds a placeholder.
- H6-6 Re-run `make eval` after H6-1 to H6-5 and compare with the first run.
- H6-7 Turn limits: every runtime tells the model when it has one turn left (submit now), and the
  filter's default `max_turns` rises from 4 to 8 (the gpt-4.1 run hit 4 while reading pages).
- H6-8 Review answer guidance: the prompt says to use a listed `Other` (or `found: false`) when no
  category fits and that a page is the `[page N]` number (1 or more); a category rejection message
  points to `Other` when the list has it.
- H6-9 The eval measures screening against a fixed protocol: after scoping runs, the eval adopts the
  criteria in a fixed protocol file under `eval/` (written for the review question, `provisional:
  true`) through the
  person's edit path, and reports scoping's own draft separately, so filter agreement no longer
  depends on which criteria a run happened to draft.
- H6-10 Re-run `make eval` with gpt-4o-mini and gpt-4.1 after H6-7 to H6-9.
- H6-11 Elided quotes: a quote with an inner ellipsis is checked fragment by fragment (each fragment
  of useful length checked as a quote, shorter ones verbatim on or next to the cited page; order is
  not checked), and the review prompt asks for one continuous passage where possible; the result
  names the weakest fragment's check.
- H6-12 Exclusion verdicts: the filter's message and prompt say, per exclusion criterion, that
  `met` means "exclude the paper for this reason", and the checklist refuses a verdict whose reason
  contradicts it only if that can be detected cheaply; otherwise prompt wording only.
- H6-13 Re-run `make eval` with both models after H6-11 and H6-12.
- H6-14 Quote check and hyphens: a hyphen at a line break may be a real one ("8B-\nInstruct"), so a
  quote matches the page whether that hyphen is kept or dropped.
- H6-15 Quote check and floats: a quote whose text runs across a figure caption or footnote that
  extraction placed inside the paragraph matches when its pieces are verbatim, in order, on the
  cited page (a gapped exact match with a minimum piece length).
- H6-16 Re-run `make eval` with both models after H6-14 and H6-15.
- H6-17 arXiv pacing: found on the owner's review, a plan's full arXiv run failed on a 429 after
  7 s. Requests are spaced by 3 s and a 429 is retried for about 45 s.
- H6-18 Quote repair: a `not_found` or `wrong_page` quote gets the review agent one repair run for
  those questions (cited pages shown); a better-checked quote replaces it. The 2026-11-02 eval
  stopped at the review gate on 3 such quotes, each a real passage reworded or with its citation
  markers dropped.
- H6-19 Synthesis output rules: the schema follows the protocol (no `research_questions` when it
  has none) and the protocol checks become output rules with correction turns; 6 turns. The
  2026-11-02 eval after H6-18 reached synthesis and failed there on a broken `research_questions` item.
- H6-20 Prose citations: the first live report cited papers only in its prose, as raw ids, so its
  Evidence and References were empty; ids in the prose become `[key]` citations and count as cited.

**H7 — Before the hand-over to a researcher** (owner's request, 2026-11-24: "I want the scoping
pipeline to complete"; taken one at a time, after H2-16; with H3-6, H3-4b and H3-4c and H5-6).
- H7-1 Screening never fails for a few undecided papers: the filter agent retries the papers it left
  without a decision once, then records each still undecided as `unsure` with the reason, for a
  person to decide (found on *Corpus Generation*: 2 of 111 papers failed the whole stage).
- H7-2 The drafted protocol is checked before it is approved: criteria that contradict each other or
  would exclude the person's own uploaded papers are flagged on the Scoping page (found on *Corpus
  Generation*: I2 excluded the papers closest to the review's subject).
- H7-3 The Review workspace (H5-10, PR #313) gets the review it is owed and is merged or closed.

**H8 — Systematic review** (owner's request, 2026-12-13: "the systematic literature review
pipeline … everything needs a good provable reason"). Reported against PRISMA 2020 with PRISMA-S;
for computing and AI reviews the SEGRESS adaptations (Kitchenham, Madeyski & Budgen, IEEE TSE 2023).
Each item's reasons and acceptance criteria are in its issue (#381–#388). Order: H8-0 first; then the
rest in parallel, each split into a (core, agent, API, exports) and b (web) where large.
- H8-0 The contract (#381): checkpoints per review type (`filter.fulltext` and `appraisal` for
  systematic only); stage-aware screening decisions; records for reports not retrieved, studies
  and their reports, appraisals, imported searches, registration, funding and competing interests,
  protocol outcomes; approval checks and API routers per track; title/abstract-only tools for a
  systematic review's `filter`.
- H8-2 Import a database export (RIS, BibTeX, PubMed `.nbib`, CSV) as a reproducible search record
  with source, platform, query, limits, filters and date; duplicates counted from the log (#382).
- H8-3 Full-text screening: one reason per exclusion, reports not retrieved kept apart from
  exclusions, reports linked into studies, the excluded-reports table (#383).
- H8-4 Blind screening by the person, the agent screening independently, disagreements adjudicated;
  agreement, kappa with prevalence and the agent's recall reported, claiming no second human (#384).
- H8-5 Appraisal per study with a published checklist (software-engineering quality criteria after
  Dybå & Dingsøyr 2008; MMAT 2018 as an alternative); quotes for judgements, "not reported" allowed
  and confirmed by a person; no overall score (#385).
- H8-6 A synthesis plan (SWiM) approved before synthesis; certainty per outcome adapted from GRADE
  for software engineering, labelled as adapted, computed in code with a person's override (#386).
- H8-7 The PRISMA 2020 checklist (every item and sub-item) and the PRISMA 2020 flow in its terms:
  records, reports, studies, and an "other methods" column (#387).
- H8-8 The methods section generated from the log, with the AI's role and its limits, and the data
  availability bundle (#388).

**H9 — Groundwork for the server** (owner's request, 2026-12-21: "I want to deploy this on a server …
move the app to django … postgres … dockerized"; the feedback items of H13 come from researchers'
notes the owner brought the same day). H9 to H14 run in order; within a milestone, items that do not
depend on each other may be built in parallel.
- H9-0 This specification, `AGENTS.md` and the decisions for the server (#459).
- H9-1 The unmerged `gather-upload-workspace` commit (4fb24aa, 57 files, 21 of them in conflict with
  `main`) is not merged; the branch stays as a reference. Its upload workspace and the removal of
  Insights are already on `main` (H2-17, H5-17). What `main` lacks is rebuilt on `main` as small PRs:
  (a) typing in a missing abstract; (b) the viewer's extras (the PRISMA flow drawn, `references.bib` as
  a list, a CSV row filter, "show the source"); (c) small page changes (Gather's "Go to Filter", the
  protocol panel from the header, the Review table full screen, minimising the chat); (d) the scoping
  interview rework, with Explore reading the chat. Two pieces change an earlier decision and wait for
  the owner's word: skipping calibration (design rule 5) and removing the Project page.
- H9-2 Counts agree everywhere: clear #439, #441, #444 and #447, and one test that every count is the
  same in `prisma.json`, the PRISMA 2020 flow, the Filter page's numbers, the exports and the methods text.
- H9-4 The work loop without its bottlenecks (#463): note files instead of shared changelog and
  decision lines, a contract PR before parallel work, no second review after an approval with minor
  findings, CI as the check the reviewer and `scripts/land.sh` read, and `docs/backlog.yaml`.
- H9-3 Browser tests (`make e2e`, Playwright, fake runtime): a scoping review and a systematic review
  from a new project to the exports. They run against the FastAPI app first and gate the port.
- H9-3b The systematic-review journey of the browser tests (#467), split from H9-3 when it did not
  fit one PR: full text, appraisal, the synthesis plan and certainty, two reviewers, PRISMA 2020.

**H10 — Django, Postgres and Docker, with no change in behaviour**
- H10-0 The contract for the port: the `Store` interface, the route table with each route's group,
  and the Postgres models, agreed in one PR before H10-2 to H10-5 are built in parallel.
- H10-1 The Django project (`src/literate_server`), settings from the environment, django-ninja under
  `/api`, `/api/health`; the Dockerfile and `compose.dev.yaml`; `make check` runs the server tests
  against Postgres in Docker; CI does the same.
- H10-2 The `Store` interface taken from `ProjectStore`; the folder store implements it; the store
  tests become a suite any store must pass.
- H10-3 The Postgres store (models, migrations, append-only records, files on the volume) passing the
  same suite.
- H10-4 The routes, ported group by group with unchanged paths and JSON: projects and status; scoping
  and chat; gather, uploads and imports; filter, learning, blind screening and full text; review;
  appraisal; synthesis, exports and reporting; settings and connections. Each group is one or more issues.
- H10-5 Stage runs as Celery tasks; a run cut off by a restart is recorded as failed and can be started
  again; events as server-sent events from Postgres.
- H10-6 Django serves the built web UI; the web UI's development proxy points at Django; `make e2e`
  passes against Django; FastAPI, `literate serve` and their tests are removed.
- H10-7 Load and failure tests: a 2,000-paper review with several people at once, the worker killed
  mid-run, the model provider answering with rate limits. Nothing lost, nothing counted twice, the run resumes.
- H10-8 The port-parity eval (§6).

**H11 — The deployment kit for AWS** (the owner deploys by hand once everything is done)
- H11-1 `compose.staging.yaml`, `compose.prod.yaml` and the Caddy project (§3.10); logs to stdout.
- H11-2 Backups: a nightly database dump and file-volume copy to S3, a restore command tested in CI
  against a local bucket stand-in, and a command that copies production into staging.
- H11-3 `docs/DEPLOY.md`: EC2 size, security group, Docker, the `.env` files, first start, migrations,
  the first admin user, backup, update and roll back; rehearsed locally with the production compose files.
- H11-4 CI builds the image and runs `make check` and `make e2e` in it. No deploy step.

**H12 — Accounts and security**
- H12-1 Logins (Django users and sessions), log-in and log-out pages, every API route behind a session.
- H12-2 Project members and roles (owner, reviewer, read-only); a user sees only their projects.
- H12-3 `by` is the logged-in user on every approval, decision, answer and overturn; the blind screening
  of H8-4 runs between real accounts, and two people can screen the same papers independently.
- H12-4 Security: upload type and size limits; login rate limits; a who-did-what record; a page that
  says where papers are sent. (Users' API keys encrypted at rest moved to H13-6, #540.)
- H12-5 A feedback button: the comment is saved with the user, project and page and read in the Django admin.

**H13 — Features from the researchers' feedback**
- H13-1 Searching returns beside upload (`LITERATE_SEARCH` on for the server): the query agent drafts
  queries and keywords from the questions; the person edits them and adds their own; the agent names
  perspectives the queries miss (another field's terms, synonyms, an opposing view).
- H13-2 An independent gap analysis once papers are gathered: the agent's own reading of what the
  library lacks, made without the person's view, shown as suggestions the person accepts or dismisses.
- H13-3 A progress bar at the top of every stage page: papers done and papers left, live.
- H13-4 Attempts: the project's state is saved; a person starts a separate attempt (other queries,
  criteria or questions), and returns to the earlier one unchanged. An attempt is a branch with its
  own records from the point it starts; it never rewrites or deletes the log it came from (rule 3).
- H13-5 A budget per project and a cost agent: before a run, the estimated range per model, whether
  the budget covers it and what is left; during a run, warnings near the limit; the tracker still refuses
  a call past the budget (§3.4).
- H13-6 A user's own models (OpenAI-compatible, Ollama, Anthropic), their API keys encrypted at rest (from H12-4, #540), with prices for the estimates, and
  a check of a new model against papers the person has already decided.
- H13-7 A protocol page: the protocol and its versions, and what each stage did under each version.
- H13-8 A metadata view of the gathered papers: year, venue, authors, source and how found, with counts.
- H13-9 A measured miss rate: a person checks a random sample of the papers the agent excluded; the
  estimated recall and its confidence interval are shown and written into the methods section.
- H13-10 Quote and claim checking in the report: every quote exists in its source (§3.8 quote check)
  and every synthesis claim traces to one; failures are shown, never hidden.
- H13-11 Difficult PDFs: an OCR fallback for scans; two-column papers, tables and very long papers
  checked; a visible "the text could not be read well" flag; titles read correctly (#431).
- H13-12 A warning when the model behind a name changes partway through a review.
- H13-13 The evals of §6 for H13-1, -2, -5, -6, -10 and -11, the replication eval and the
  planted-instructions eval, each with its feature. (The search evals, `eval-search` and
  `eval-replication`, were taken out with the connectors in #974.)

**H14 — The web UI's structure, speed and use**
- H14-1 Real routes (a URL per project and stage) and one fixed layout: the project header and progress
  bar, the stages, the work area, the evidence and chat panels. Built right after H10.
- H14-2 A folder per feature, a data-fetching layer, and a small set of shared components; the large
  pages are split as H12 and H13 touch them.
- H14-3 Speed: page code loaded on demand, only visible rows drawn in long lists, live updates that do
  not redraw the page.
- H14-4 A pass over wording, empty states, errors and keyboard use.

**H15 — Grounded scoping interview** (owner's plan, 2027-01-01: the agent never invents a default;
code, not a prompt, decides what is confirmed). Lives in `src/literate/stages/grounded/`; the current
interview stays the default until H15-6 passes.
- H15-1a The interview state (ten slots, each with status, source and the person's words) and the
  deterministic quote checks; saved as the `scoping_state` document.
- H15-1b The updater, the only code that changes a slot's status: pasted papers masked, protected
  values kept only when their quote holds them, "you pick" never consent, "yes" confirms only what was
  shown.
- H15-2 The extractor (a quoted proposal per message) and the router (skip rules, one next action,
  vague words, lettered options for a delegated slot).
- H15-3 The interviewer with an output guard, the controller, and the chat behind
  `LITERATE_SCOPING_INTERVIEW=grounded`.
- H15-4 Drafting and the code-checked gates: scope against resources, vague words, sub-questions
  matched to outcomes; flags and their resolution.
- H15-5 The seed-paper and contradiction gates; the state saved as a `Protocol` with the person's
  words behind each protected value; approval.
- H15-6 The persona eval, with personas built from published reviews.
- H15-7 The live state on the Scoping page, with direct edits.
- H15-8 Amending the protocol after piloting 25 abstracts.

**Release gates before researchers get access** (not backlog items; the Lead records each in
`docs/PROGRESS.md`): one researcher runs a real review on staging from a short test script and what
they hit is fixed; the web UI is checked against Section 508 and WCAG 2.1 AA (keyboard, contrast, screen
readers); the owner confirms the users' rules on sending unpublished material to a model provider, and
the page of H12-4 says what is true.

**Later** (not scheduled): email when a long run ends or a stage waits for approval; error tracking and
an admin page of spend and runs per user; a sample project for new accounts; automatic deploys.
