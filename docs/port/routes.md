# The route table (H10-0 contract, ported in H10-4)

Every route of the API, one row each (until H10-6b, every route the FastAPI app served; the
`function` column now names the Django handler, `literate_server.routes.<module>.<function>`),
with the H10-4 issue that ported it (SPEC §7: a projects and status, b scoping and chat, c gather, uploads and imports, d filter, learning, blind screening and full text, e review,
f appraisal, g synthesis, exports and reporting, h settings and connections). Django serves each
under `/api` with the same path, body, status codes and `{"detail": …}` errors (SPEC §3.10).

- **lock:** `write`: takes the project's write lock (refused with 409 while a job runs on the
  project); `read`: takes the lock without refusing (a read that may repair `project.yaml`);
  `no`: no lock. Routes that start a background job are `write`: they check and queue under the lock.
- **stream:** `SSE`: server-sent events (`events`, which H10-5 moves onto Postgres); `file`: the body
  is a stored file streamed back; `no`: a JSON (or small download) response.

`tests/api/test_route_table.py` fails when a route of the Django server is missing from this table,
is listed twice, or the table names a route, handler or group that does not exist. The groups and
their ports are history now (H10-4, #485 to #506): FastAPI was removed in H10-6b (#519), and the
API tests run on Django only (`tests/api/backends.py`).

| method | path | function | group | lock | stream |
|---|---|---|---|---|---|
| POST | `/projects` | `projects.create_project` | H10-4a | write | no |
| GET | `/config` | `config.config` | H10-4h | no | no |
| POST | `/config/connectors/check` | `config.check_connectors` | H10-4h | no | no |
| POST | `/config/llm/check` | `config.check_llm_route` | H10-4h | no | no |
| GET | `/projects/{slug}/config` | `config.review_config` | H10-4h | no | no |
| PUT | `/projects/{slug}/config` | `config.set_review_config` | H10-4h | write | no |
| GET | `/projects/{slug}/cost-estimate` | `config.cost_estimate` | H10-4h | no | no |
| GET | `/projects` | `projects.list_projects` | H10-4a | no | no |
| GET | `/projects/{slug}` | `projects.status` | H10-4a | read | no |
| GET | `/projects/{slug}/flow` | `projects.flow` | H10-4a | read | no |
| GET | `/projects/{slug}/checkpoints/{checkpoint}` | `projects.show` | H10-4a | no | no |
| GET | `/projects/{slug}/progress/{checkpoint}` | `projects.progress` | H10-4a | no | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/approve` | `projects.approve` | H10-4a | write | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/send-back` | `projects.send_back` | H10-4a | write | no |
| POST | `/projects/{slug}/go-back` | `projects.go_back` | H10-4a | write | no |
| PUT | `/projects/{slug}/checkpoints/scoping/protocol` | `scoping.edit_protocol` | H10-4b | write | no |
| POST | `/projects/{slug}/protocol/amendments` | `scoping.amend` | H10-4b | write | no |
| GET | `/projects/{slug}/protocol/amendments` | `scoping.list_amendments` | H10-4b | no | no |
| GET | `/projects/{slug}/protocol/versions` | `scoping.protocol_versions` | H10-4b | no | no |
| GET | `/projects/{slug}/protocol/versions/{version}` | `scoping.protocol_version` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/run` | `scoping.run_scoping_job` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/talk` | `scoping.talk` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/open` | `scoping.open_chat` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/confirm` | `scoping.confirm` | H10-4b | write | no |
| GET | `/projects/{slug}/checkpoints/scoping/understanding` | `scoping.understanding` | H10-4b | no | no |
| PUT | `/projects/{slug}/checkpoints/scoping/understanding` | `scoping.edit_summary` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/revise` | `scoping.revise_job` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/explore` | `scoping.explore_job` | H10-4b | write | no |
| GET | `/projects/{slug}/checkpoints/scoping/directions` | `scoping.directions` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/directions/{direction}/draft` | `scoping.draft_direction` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/scoping/criteria-trial` | `scoping.criteria_trial_job` | H10-4b | write | no |
| GET | `/projects/{slug}/checkpoints/scoping/criteria-trial` | `scoping.criteria_trial` | H10-4b | no | no |
| POST | `/projects/{slug}/checkpoints/scoping/suggestions/{suggestion}/accept` | `scoping.accept_suggestion_route` | H10-4b | write | no |
| POST | `/projects/{slug}/checkpoints/gather.search/approve-queries` | `gather.approve_queries` | H10-4c | write | no |
| PUT | `/projects/{slug}/checkpoints/gather.search/plan` | `gather.edit_plan` | H10-4c | write | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/run` | `projects.run_agent_job` | H10-4a | write | no |
| PUT | `/projects/{slug}/files/{name}` | `gather.upload` | H10-4c | write | no |
| GET | `/projects/{slug}/attachments` | `scoping.attachments` | H10-4b | no | no |
| PUT | `/projects/{slug}/attachments/{name}` | `scoping.attach` | H10-4b | write | no |
| DELETE | `/projects/{slug}/attachments/{name}` | `scoping.detach` | H10-4b | write | no |
| POST | `/projects/{slug}/decisions` | `screening.decide` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/guide` | `screening.screening_guide` | H10-4d | no | no |
| GET | `/projects/{slug}/screening/guide/{version}` | `screening.screening_guide_version` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/guide/draft` | `screening.draft_screening_guide` | H10-4d | write | no |
| POST | `/projects/{slug}/screening/check/accept` | `screening.accept_blind_check` | H10-4d | write | no |
| POST | `/projects/{slug}/screening/miss-rate` | `screening.start_miss_rate` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/overturns` | `screening.screening_overturns` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/rescreen` | `screening.rescreen_job` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/rounds` | `screening.screening_rounds` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/model-check` | `screening.model_check_job` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/model-check` | `screening.model_check_results` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/rounds` | `screening.start_screening_round` | H10-4d | write | no |
| PUT | `/projects/{slug}/screening/guide` | `screening.put_screening_guide` | H10-4d | write | no |
| POST | `/projects/{slug}/screening/guide/adopt` | `screening.adopt_screening_guide` | H10-4d | write | no |
| GET | `/projects/{slug}/screening/notes` | `screening.get_screening_notes` | H10-4d | no | no |
| POST | `/projects/{slug}/screening/notes` | `screening.post_screening_note` | H10-4d | write | no |
| POST | `/projects/{slug}/confirmations` | `screening.confirm` | H10-4d | write | no |
| POST | `/projects/{slug}/checkpoints/{checkpoint}/submit` | `projects.submit_manual` | H10-4a | write | no |
| POST | `/projects/{slug}/answers` | `answers.answer` | H10-4e | write | no |
| POST | `/projects/{slug}/answers/verify` | `answers.verify` | H10-4e | write | no |
| GET | `/projects/{slug}/notes/{paper}` | `answers.read_note` | H10-4e | no | no |
| PUT | `/projects/{slug}/notes/{paper}` | `answers.note` | H10-4e | write | no |
| POST | `/projects/{slug}/export` | `reports.export` | H10-4g | write | no |
| GET | `/projects/{slug}/insights` | `reports.project_insights` | H10-4g | no | no |
| GET | `/projects/{slug}/reports` | `reports.list_reports` | H10-4g | no | no |
| GET | `/projects/{slug}/reports/{name}` | `reports.download_report` | H10-4g | no | file |
| POST | `/projects/{slug}/merges` | `projects.retry_merges` | H10-4a | write | no |
| GET | `/projects/{slug}/papers` | `gather.list_papers` | H10-4c | no | no |
| GET | `/projects/{slug}/papers/{paper_id}` | `gather.get_paper` | H10-4c | no | no |
| GET | `/projects/{slug}/papers/{paper_id}/pdf` | `gather.get_paper_pdf` | H10-4c | no | file |
| GET | `/projects/{slug}/papers/{paper_id}/pages` | `gather.get_paper_pages` | H10-4c | no | no |
| PUT | `/projects/{slug}/papers/{paper_id}/abstract` | `gather.set_abstract` | H10-4c | write | no |
| GET | `/projects/{slug}/searches/{run_id}` | `gather.get_search_run` | H10-4c | no | no |
| GET | `/projects/{slug}/jobs/{job_id}` | `projects.job_status` | H10-4a | no | no |
| POST | `/projects/{slug}/chat` | `scoping.chat` | H10-4b | write | no |
| GET | `/projects/{slug}/chat` | `scoping.chat_history` | H10-4b | no | no |
| GET | `/projects/{slug}/events` | `projects.events` | H10-4a | no | SSE |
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
| POST | `/projects/{slug}/fulltext/studies/unlink` | `fulltext.unlink` | H10-4d | write | no |
| GET | `/projects/{slug}/gaps` | `gather.get_gaps` | H10-4c | no | no |
| POST | `/projects/{slug}/gaps/decide` | `gather.decide_gap` | H10-4c | write | no |
| POST | `/projects/{slug}/gaps/run` | `gather.run_gaps` | H10-4c | write | no |
| GET | `/projects/{slug}/query-help` | `gather.query_help_view` | H10-4c | read | no |
| PUT | `/projects/{slug}/query-help` | `gather.save_query_help` | H10-4c | write | no |
| POST | `/projects/{slug}/query-help/run` | `gather.run_query_help` | H10-4c | write | no |
| GET | `/projects/{slug}/imports` | `gather.list_imports` | H10-4c | read | no |
| POST | `/projects/{slug}/imports` | `gather.create_import` | H10-4c | write | no |
| GET | `/projects/{slug}/dual` | `dual.dual_state` | H10-4d | read | no |
| POST | `/projects/{slug}/dual/adjudications` | `dual.record_adjudication` | H10-4d | write | no |
| GET | `/projects/{slug}/synthesis-plan` | `reports.view` | H10-4g | read | no |
| POST | `/projects/{slug}/synthesis-plan/run` | `reports.run_plan_job` | H10-4g | write | no |
| PUT | `/projects/{slug}/synthesis-plan` | `reports.edit` | H10-4g | write | no |
| POST | `/projects/{slug}/synthesis-plan/approve` | `reports.approve` | H10-4g | write | no |
| POST | `/projects/{slug}/certainty/run` | `reports.run_certainty_job` | H10-4g | write | no |
| POST | `/projects/{slug}/certainty/override` | `reports.override` | H10-4g | write | no |
| GET | `/projects/{slug}/reporting` | `reports.get_reporting` | H10-4g | read | no |
| PUT | `/projects/{slug}/reporting` | `reports.put_reporting` | H10-4g | write | no |

Routes added after the port are filed under the group of the routes they sit beside: `GET /projects/{slug}/cost-estimate` (under H10-4h) is new in H13-5 (#599).
