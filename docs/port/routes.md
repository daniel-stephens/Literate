# The route table (H10-0 contract, ported in H10-4)

Every route the FastAPI app serves today (`src/literate/api/app.py` and the routers it includes), one
row each, with the H10-4 issue that ports it (SPEC §7: a projects and status, b scoping and chat,
c gather, uploads and imports, d filter, learning, blind screening and full text, e review,
f appraisal, g synthesis, exports and reporting, h settings and connections). Django serves each
under `/api` with the same path, body, status codes and `{"detail": …}` errors (SPEC §3.10).

- **lock:** `write`: takes the project's write lock (refused with 409 while a job runs on the
  project); `read`: takes the lock without refusing (a read that may repair `project.yaml`);
  `no`: no lock. Routes that start a background job are `write`: they check and queue under the lock.
- **stream:** `SSE`: server-sent events (`events`, which H10-5 moves onto Postgres); `file`: the body
  is a stored file streamed back; `no`: a JSON (or small download) response.

`tests/api/test_route_table.py` fails when a route is missing from this table, is listed twice, or the
table names a route, function or group that does not exist. It is kept true until H10-6 removes
FastAPI.

**Porting a group** (H10-4a1, #485): the API tests run on both servers through the `backend` fixture
of `tests/api/backends.py`. On Django a test is skipped at its first request to a route whose group
is in `UNPORTED` there. To port a group: add `src/literate_server/routes/<group>.py` with
`register(api, ctx)` to `ROUTE_MODULES` in `literate_server/api.py` (handlers call the same core
functions as the FastAPI routes, through the shared `ApiContext`), remove the group from `UNPORTED`,
and make its tests pass on both backends: on Django `ProjectFlow.create`/`open` already use Postgres,
a test that opens `ProjectStore` itself uses `backend.open` instead, and one that edits files on
disk is marked `@pytest.mark.folder_only("why")`. Every group, H10-4a to H10-4h, is ported (#486, #488, #499–#506); `UNPORTED` is empty.

A group may be ported in parts: `PARTS` in `tests/api/backends.py` gives each of its routes a part
by the module of its function, and `UNPORTED` names the parts. H10-4d is ported in two parts:
H10-4d1 (the `app.*` screening routes, #497) and H10-4d2 (`fulltext.*` and `dual.*`, #498).

| method | path | function | group | lock | stream |
|---|---|---|---|---|---|
| POST | `/projects` | `app.create_project` | H10-4a | write | no |
| GET | `/config` | `app.config` | H10-4h | no | no |
| POST | `/config/connectors/check` | `app.check_connectors` | H10-4h | no | no |
| POST | `/config/llm/check` | `app.check_llm_route` | H10-4h | no | no |
| GET | `/projects/{slug}/config` | `app.review_config` | H10-4h | no | no |
| PUT | `/projects/{slug}/config` | `app.set_review_config` | H10-4h | write | no |
| GET | `/projects` | `app.list_projects` | H10-4a | no | no |
| GET | `/projects/{slug}` | `app.status` | H10-4a | read | no |
| GET | `/projects/{slug}/checkpoints/{checkpoint}` | `app.show` | H10-4a | no | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/approve` | `app.approve` | H10-4a | write | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/send-back` | `app.send_back` | H10-4a | write | no |
| POST | `/projects/{slug}/go-back` | `app.go_back` | H10-4a | write | no |
| PUT | `/projects/{slug}/checkpoints/scoping/protocol` | `app.edit_protocol` | H10-4b | write | no |
| POST | `/projects/{slug}/protocol/amendments` | `app.amend` | H10-4b | write | no |
| GET | `/projects/{slug}/protocol/amendments` | `app.list_amendments` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/run` | `app.run_scoping_job` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/talk` | `app.talk` | H10-4b | write | no |
| GET | `/projects/{slug}/checkpoints/scoping/understanding` | `app.understanding` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/revise` | `app.revise_job` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/explore` | `app.explore_job` | H10-4b | write | no |
| GET | `/projects/{slug}/checkpoints/scoping/directions` | `app.directions` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/directions/{direction}/draft` | `app.draft_direction` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/criteria-trial` | `app.criteria_trial_job` | H10-4b | write | no |
| GET | `/projects/{slug}/checkpoints/scoping/criteria-trial` | `app.criteria_trial` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/suggestions/{suggestion}/accept` | `app.accept_suggestion_route` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/gather.search/approve-queries` | `app.approve_queries` | H10-4c | write | no |
| PUT | `/projects/{slug}/checkpoints/gather.search/plan` | `app.edit_plan` | H10-4c | write | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/run` | `app.run_agent_job` | H10-4a | write | no |
| PUT | `/projects/{slug}/files/{name}` | `app.upload` | H10-4c | write | no |
| GET | `/projects/{slug}/attachments` | `app.attachments` | H10-4b | no | no |
| PUT | `/projects/{slug}/attachments/{name}` | `app.attach` | H10-4b | write | no |
| DELETE | `/projects/{slug}/attachments/{name}` | `app.detach` | H10-4b | write | no |
| POST | `/projects/{slug}/decisions` | `app.decide` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/guide` | `app.screening_guide` | H10-4d | no | no |
| GET | `/projects/{slug}/screening/guide/{version}` | `app.screening_guide_version` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/guide/draft` | `app.draft_screening_guide` | H10-4d | write | no |
| POST | `/projects/{slug}/screening/check/accept` | `app.accept_blind_check` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/overturns` | `app.screening_overturns` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/rescreen` | `app.rescreen_job` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/rounds` | `app.screening_rounds` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/rounds` | `app.start_screening_round` | H10-4d | write | no |
| PUT | `/projects/{slug}/screening/guide` | `app.put_screening_guide` | H10-4d | write | no |
| POST | `/projects/{slug}/screening/guide/adopt` | `app.adopt_screening_guide` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/notes` | `app.get_screening_notes` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/notes` | `app.post_screening_note` | H10-4d | write | no |
| POST | `/projects/{slug}/confirmations` | `app.confirm` | H10-4d | write | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/submit` | `app.submit_manual` | H10-4a | write | no |
| POST | `/projects/{slug}/answers` | `app.answer` | H10-4e | write | no |
| POST | `/projects/{slug}/answers/verify` | `app.verify` | H10-4e | write | no |
| GET | `/projects/{slug}/notes/{paper}` | `app.read_note` | H10-4e | no | no |
| PUT | `/projects/{slug}/notes/{paper}` | `app.note` | H10-4e | write | no |
| POST | `/projects/{slug}/export` | `app.export` | H10-4g | write | no |
| GET | `/projects/{slug}/insights` | `app.project_insights` | H10-4g | no | no |
| GET | `/projects/{slug}/reports` | `app.list_reports` | H10-4g | no | no |
| GET | `/projects/{slug}/reports/{name}` | `app.download_report` | H10-4g | no | file |
| POST | `/projects/{slug}/merges` | `app.retry_merges` | H10-4a | write | no |
| GET | `/projects/{slug}/papers` | `app.list_papers` | H10-4c | no | no |
| GET | `/projects/{slug}/papers/{paper_id}` | `app.get_paper` | H10-4c | no | no |
| PUT | `/projects/{slug}/papers/{paper_id}/abstract` | `app.set_abstract` | H10-4c | write | no |
| GET | `/projects/{slug}/papers/{paper_id}/pdf` | `app.get_paper_pdf` | H10-4c | no | file |
| GET | `/projects/{slug}/papers/{paper_id}/pages` | `app.get_paper_pages` | H10-4c | no | no |
| GET | `/projects/{slug}/searches/{run_id}` | `app.get_search_run` | H10-4c | no | no |
| GET | `/projects/{slug}/jobs/{job_id}` | `app.job_status` | H10-4a | no | no |
| POST | `/projects/{slug}/chat` | `app.chat` | H10-4b | write | no |
| GET | `/projects/{slug}/chat` | `app.chat_history` | H10-4b | no | no |
| GET | `/projects/{slug}/events` | `app.events` | H10-4a | no | SSE |
| GET | `/projects/{slug}/appraisal` | `appraisal.appraisal_view` | H10-4f | read | no |
| POST | `/projects/{slug}/appraisal/run` | `appraisal.run_job` | H10-4f | write | no |
| POST | `/projects/{slug}/appraisal/confirm` | `appraisal.confirm_item` | H10-4f | write | no |
| POST | `/projects/{slug}/appraisal/confirm-study` | `appraisal.confirm_all` | H10-4f | write | no |
| POST | `/projects/{slug}/appraisal/override` | `appraisal.override_item` | H10-4f | write | no |
| POST | `/projects/{slug}/appraisal/design` | `appraisal.design_item` | H10-4f | write | no |
| GET | `/projects/{slug}/fulltext` | `fulltext.fulltext_state` | H10-4d | read | no |
| POST | `/projects/{slug}/fulltext/run` | `fulltext.run_job` | H10-4d | write | no |
| POST | `/projects/{slug}/fulltext/decisions` | `fulltext.decide` | H10-4d | write | no |
| POST | `/projects/{slug}/fulltext/confirmations` | `fulltext.confirm` | H10-4d | write | no |
| POST | `/projects/{slug}/fulltext/retrievals` | `fulltext.retrieval` | H10-4d | write | no |
| POST | `/projects/{slug}/fulltext/studies` | `fulltext.link` | H10-4d | write | no |
| GET | `/projects/{slug}/imports` | `imports.list_imports` | H10-4c | read | no |
| POST | `/projects/{slug}/imports` | `imports.create_import` | H10-4c | write | no |
| GET | `/projects/{slug}/dual` | `dual.dual_state` | H10-4d | read | no |
| POST | `/projects/{slug}/dual/adjudications` | `dual.record_adjudication` | H10-4d | write | no |
| GET | `/projects/{slug}/synthesis-plan` | `synthesis_plan.view` | H10-4g | read | no |
| POST | `/projects/{slug}/synthesis-plan/run` | `synthesis_plan.run_plan_job` | H10-4g | write | no |
| PUT | `/projects/{slug}/synthesis-plan` | `synthesis_plan.edit` | H10-4g | write | no |
| POST | `/projects/{slug}/synthesis-plan/approve` | `synthesis_plan.approve` | H10-4g | write | no |
| POST | `/projects/{slug}/certainty/run` | `synthesis_plan.run_certainty_job` | H10-4g | write | no |
| POST | `/projects/{slug}/certainty/override` | `synthesis_plan.override` | H10-4g | write | no |
| GET | `/projects/{slug}/reporting` | `reporting.get_reporting` | H10-4g | read | no |
| PUT | `/projects/{slug}/reporting` | `reporting.put_reporting` | H10-4g | write | no |
