# Architecture notes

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
  `brief` (`brief/brief.vNNN.md`), `protocol` (`protocol/questions.vNNN.yaml`) or `report`
  (`reports/report.vNNN.md`). `read_latest`, `read_version` and `list_versions` read them. The file is
  created exclusively (hard link from the temp file; on file systems without hard links such as exFAT
  or some network mounts, an `O_EXCL` create), so a duplicate version number is an error, never an
  overwrite.
- **Logs are append-only.** `append(log, record)` adds one JSON line to `decisions`, `answers`, `chat`,
  `events` or `costs`, after checking the record is the log's model (`Decision`, `Answer`,
  `ChatMessage`, `Event`, `CostRecord` in `literate.core.models`) and re-validating its values, so a
  record built with `model_construct` cannot poison the log. Models also validate on assignment.
  `read(log)` returns the records in order and names the line number if one cannot be parsed.
  There is no method that truncates or rewrites a log.
- **Names are validated.** Slugs match `[a-z0-9][a-z0-9-]{0,63}`, paper and run ids
  `[A-Za-z0-9][A-Za-z0-9_-]{0,127}`, upload names a single safe path component (Unicode letters and
  digits, `.`, `_`, space, `-`; NFC-normalised; no leading dot, no trailing space or dot). Anything
  else raises `InvalidNameError` before any path is built.
- **Every write re-validates.** `write_paper`, `write_pages`, `write_search_run` and `append` validate
  the record's current values before writing (`model_copy(update=…)` and `model_construct` bypass
  pydantic's checks). Every read wraps a parse or validation failure, or a missing log file, in
  `CorruptProjectError`, so callers catch one family: `StoreError`.
- **Fixed identity.** `update_meta` refuses to change `slug` or `created`; `open` raises
  `CorruptProjectError` if `project.yaml` cannot be parsed or names a different slug than its folder.
- **Platform note.** The directory fsync after a write is skipped on Windows, where a directory cannot
  be opened for fsync; writes stay atomic there, only durability across a power loss is weaker.

Other files: `write_paper`/`read_paper`/`list_papers` (`papers/<id>.json`, `PaperRecord`),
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
