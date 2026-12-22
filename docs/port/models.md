# The Postgres tables (H10-0 contract, built in H10-3)

The shape of the tables the Postgres store of H10-3 creates to implement `Store`
(`src/literate/core/store_api.py`, SPEC §3.10). Column names are a sketch; H10-3 may rename them, but
not change what each table holds, its keys, its append-only rule or its indexes without a
`decisions/` note. Every table has `project_id` → `projects.id` (`ON DELETE RESTRICT`: a project is
never deleted with its records). Text keys that a list returns sorted (`paper_id`, `run_id`, `name`)
use `COLLATE "C"`, so the order matches Python's `sorted` in the folder store.

Records are stored as JSONB in the form the folder store writes (`model_dump(mode="json")`, after
re-validation), so a record reads back as the same model. Columns beside the JSONB copy the fields
that reads filter or join on; the JSONB is the record, the columns are indexes into it.

## Projects

| table | columns | notes |
|---|---|---|
| `projects` | `id` bigserial, `slug` text unique, `meta` JSONB (the whole `ProjectMeta`), `config_text` text null, `created` timestamptz | `slug` validated as in `core/paths.py`. `update_meta` is `SELECT … FOR UPDATE`, merge, `UPDATE` in one transaction (the "re-read before merging" guarantee). `create` inserts the row and its empty records in one transaction, so a half-made project is never visible. `location` is `postgres:<slug>`. |

## Append-only logs: one table per log

One table per `LogName`, all with the same core:

`id` bigserial, `project_id`, `seq` integer (1, 2, 3 … per project and log), `record` JSONB,
`recorded_at` timestamptz default `now()`, unique `(project_id, seq)`.

| table | extra columns (copied from `record`) |
|---|---|
| `log_decisions` | `paper_id`, `stage`, `by` |
| `log_answers` | `paper_id`, `question_id`, `by` |
| `log_chat` | none |
| `log_events` | `kind`, `stage` |
| `log_costs` | `stage`, `usd` numeric |
| `log_retrievals` | `paper_id` |
| `log_studies` | `study_id` |
| `log_appraisals` | `study_id`, `paper_id` |

- **Append-only.** No `UPDATE` or `DELETE` on these tables, ever, and no migration edits their rows
  (AGENTS.md §4). A database trigger enforces it (migration `0003_append_only`, `decisions/478.md`):
  `BEFORE UPDATE OR DELETE` on every log table and `document_versions` raises, whoever writes;
  `TRUNCATE` is not refused. A test proves an update and a delete are refused.
- **Order.** `seq` is assigned in the inserting transaction as `max(seq) + 1` for the project and log,
  under a per-project lock (`pg_advisory_xact_lock`, held to commit, so rows commit in `seq` order). `read` is
  `ORDER BY seq`, which is append order. `seq` of `log_events` is the events cursor:
  `read_events_since(n)` is `WHERE seq > n ORDER BY seq`, `last_event_number()` is `max(seq)` (0 for
  none), and both are the ids the event stream sends.
- **Hot reads and their indexes.** Every stage reads a whole log: the unique `(project_id, seq)` index
  serves it, and the events stream's `seq > n`. Also `(project_id, paper_id)` on decisions, answers,
  retrievals and appraisals (a paper's history in the viewer and the screening tables), and
  `(project_id, kind)` on events (jobs: `job.queued` to find the next job number).

## Versioned documents

| table | columns | notes |
|---|---|---|
| `document_versions` | `project_id`, `kind` text (a `DocumentKind`), `number` integer, `text` text, `created` timestamptz | unique `(project_id, kind, number)`. Append-only like the logs. `write_version` inserts `max(number) + 1` (from 1, no gaps); a racing writer waits for the per-project lock and gets the next number (both succeed); the unique constraint is the backstop (`StoreError`, never an overwrite; `decisions/478.md`). `version_info` gives `name` as the folder file name (`report.v003.md`), `size` as the UTF-8 byte length, `modified` as `created`. |

## Replaceable records

Created or replaced whole; a replace is one `INSERT … ON CONFLICT … DO UPDATE` (atomic).

| table | columns | key and notes |
|---|---|---|
| `papers` | `project_id`, `paper_id`, `record` JSONB, `updated` | unique `(project_id, paper_id)` |
| `page_texts` | `project_id`, `paper_id`, `volume_path`, `bytes`, `sha256`, `updated` | unique `(project_id, paper_id)`; the pages JSON is on the file volume (SPEC §3.10), written before the row commits |
| `search_runs` | `project_id`, `run_id`, `record` JSONB, `updated` | unique `(project_id, run_id)`; `create_search_run` is a plain `INSERT` (the conflict is `RecordExistsError`) |
| `notes` | `project_id`, `paper_id`, `text`, `updated` | unique `(project_id, paper_id)` |
| `report_artifacts` | `project_id`, `name` (one of `REPORT_ARTIFACTS`), `volume_path`, `bytes`, `sha256`, `updated` | unique `(project_id, name)`; bytes on the volume |

## Files and attachments (metadata in Postgres, bytes on the file volume)

| table | columns | key and notes |
|---|---|---|
| `files` | `project_id`, `name`, `volume_path`, `bytes`, `sha256`, `updated` | unique `(project_id, name)` (the exact name replaces itself) and unique `(project_id, lower(name))`, which is the "differs only in case" refusal (`RecordExistsError`) |
| `attachments` | `project_id`, `name`, `volume_path`, `bytes`, `sha256`, `text` text, `updated` (when it was added; withdrawing does not change it), `withdrawn_as` text null, `withdrawn` timestamptz null | unique `(project_id, name) WHERE withdrawn_as IS NULL` (one listed attachment per name); unique `(project_id, withdrawn_as)`. A row is never deleted; the only update is withdrawing it once (`withdrawn_as` = `<nnn>-<name>`, `nnn` one above the project's highest). |

Bytes go to the volume first (temp file, `fsync`, rename), then the row commits; a file on the volume
without a row is garbage that a later write may replace, never a record. H10-3 names every file by
its SHA-256, `<LITERATE_FILES_DIR>/<slug>/blobs/<sha256>`, so bytes never change under a row; a
read checks the hash, and a write of the same bytes rewrites a damaged copy (`decisions/478.md`).

U+0000 is stripped from text where it enters (PDF page text, attachment text), and the Postgres
store refuses a value still holding one (`NulCharacterError`, a `StoreError`) before writing.

## Jobs (H10-5)

| table | columns | key and notes |
|---|---|---|
| `jobs` | `project_id`, `job_id` text, `kind`, `name`, `stage` null, `args` JSONB, `files_dir`, `state` (`queued`, `running`, `done`, `failed`), `result` JSONB null, `error` null, `worker` (`<hostname>:<pid>:<thread>` that runs it) null, `queued`, `started` null, `ended` null | unique `(project_id, job_id)`. Not a record of the review (the `job.*` events are): the worker updates `state` as the job runs. A project with a `queued` or `running` row refuses writes. |

## The data bundle

`layout_files(names)` renders the same paths and bytes the folder store would hold: `project.yaml`
from `projects.meta` (YAML, keys in model order), each `<log>.jsonl` from its table in `seq` order
(`json.dumps(record, sort_keys=True)` plus a newline), version files from `document_versions`, and
`searches/`, `reports/` and `files/` from their tables and the volume. The port-parity eval (H10-8)
compares the two stores' bundles.
