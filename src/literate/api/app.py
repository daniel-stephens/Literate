"""The HTTP API for the scoping web UI (SPEC §3.9 API, backlog H1-4).

:func:`create_app` builds a FastAPI app over the same :class:`~literate.core.flow.ProjectFlow` the
CLI drives, so the approval rule stays in the stage machine (SPEC §2 rule 1): the only routes that
change a checkpoint are approve, send-back and edit, and each needs a person's id. Responses carry
the same facts as the CLI's ``--json`` output. ``GET /projects/{slug}/events`` streams
``events.jsonl`` as server-sent events, so anything the CLI or an agent records shows up in the UI.

Errors are JSON ``{"detail": <message>}``: 404 for an unknown project, 409 for a refused
transition, 422 for invalid input, 500 for a store that cannot be read or written (a corrupt file,
a disk error).

FastAPI runs these routes on a thread pool, so every route that writes holds its project's lock:
two approvals sent at once are decided one after the other, and the second is refused by the
machine. The status route takes the lock too, because building the machine can repair
``project.yaml`` from ``events.jsonl``; reads that build no machine (drafts, chat,
events) take none.
Independently, ``ProjectStore.update_meta`` re-reads ``project.yaml`` before merging, so a store
opened earlier can never write stale fields back. One local user (SPEC §4): no
authentication; ``literate serve`` binds to 127.0.0.1. Later stages add routes here (H5-1).
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from literate import __version__
from literate.api.config import check_all, check_llm, server_config
from literate.connectors.base import FACTORIES, searching_enabled
from literate.core.amend import AmendError, amend_protocol, amendments
from literate.core.answers import AnswerError
from literate.core.attachments import (
    MAX_ATTACHMENT_BYTES,
    AttachmentError,
    add_attachment,
    list_attachments,
    remove_attachment,
)
from literate.core.brief import BriefMissingError
from literate.core.decisions import DecisionError
from literate.core.directions import DirectionsError, directions_from_yaml, draft_request
from literate.core.flow import ProjectFlow, require_searching
from literate.core.guide import (
    GuideError,
    GuideNotFoundError,
    add_screening_note,
    adopt_guide,
    adopted_guide,
    guide_to_yaml,
    read_guide,
    screening_notes,
    write_guide,
)
from literate.core.holdout import MAX_REASON as MAX_CHECK_REASON
from literate.core.holdout import accept_check
from literate.core.insights import insights
from literate.core.jobs import JobRunner
from literate.core.machine import ApprovalError, StageMachine, TransitionError
from literate.core.models import PaperRecord
from literate.core.overturns import (
    OVERTURN_BATCH,
    overturns,
    overturns_since_guide,
    stale_decisions,
)
from literate.core.paths import InvalidNameError, projects_root, validate_id, validate_slug
from literate.core.protocol import ProtocolError
from literate.core.queryplan import QueryPlanError
from literate.core.review_config import (
    ReviewConfigError,
    http_url,
    load_config,
    resolve_agent,
    review_budget,
    runtime_options,
    save_config,
)
from literate.core.review_types import UnknownBundleError
from literate.core.stages import CHECKPOINTS, is_checkpoint
from literate.core.store import (
    ProjectExistsError,
    ProjectNotFoundError,
    ProjectStore,
    StoreError,
    UnknownRecordError,
)
from literate.core.views import checkpoint_view
from literate.export.report import EXPORT_FILES, export_all
from literate.ingest.upload import UploadError, library_summary, submit_library, upload_data
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.select import make_runtime, runtime_name_from_env
from literate.stages.chat import MAX_MESSAGE, chat_turn
from literate.stages.criteria_trial import check_trial, latest_criteria_trial, try_criteria
from literate.stages.explore import explore_scoping
from literate.stages.filter import check_rescreen, rescreen_with_guide, run_filter
from literate.stages.guide_agent import check_draft, draft_guide
from literate.stages.interview import (
    EditError,
    chat_view,
    confirm_answer,
    edit_understanding,
    interview_ready,
    latest_understanding,
    open_interview,
    pending_question,
    question_limit,
    questions_asked,
    scoping_interview,
)
from literate.stages.learning import check_round, rounds_view, start_next_round
from literate.stages.review import run_review
from literate.stages.scoping import (
    accept_suggestion,
    load_question_lists,
    run_scoping,
    start_revision,
)
from literate.stages.search import (
    edit_query_plan,
    prepare_plan_edit,
    queries_ready,
    run_query_agent,
    run_searches,
)
from literate.stages.snowball import run_snowball
from literate.stages.synthesis import run_synthesis


class RuntimeFactory(Protocol):
    """Builds a runtime by name: :func:`~literate.runtime.select.make_runtime`, or a test's fake."""

    def __call__(self, name: str, tracker: CostTracker, **options: Any) -> AgentRuntime:
        """The runtime ``name``, recording to ``tracker``; ``options`` go to its constructor."""
        ...


API_ACTOR = "literate-api"
"""The ``by`` on the project-creation transitions the API makes itself (never approvals)."""
POLL_SECONDS = 0.5
"""How often the event stream looks for new lines in ``events.jsonl``."""
HEARTBEAT_SECONDS = 15.0
"""Quiet time after which a followed stream sends a ``ping``, so a client can tell it is alive."""
PING = "event: ping\ndata: \n\n"
"""The heartbeat: a named event without an id, so the browser's ``Last-Event-ID`` is unchanged."""


class NewProject(BaseModel):
    """Body of ``POST /projects``."""

    slug: str
    name: str = Field(min_length=1, pattern=r"\S")
    review_type: str
    settings_bundle: str | None = None


class HumanAction(BaseModel):
    """Body of approve: the person's id (no default: an approval must name a person)."""

    by: str


class GoBack(HumanAction):
    """Body of go-back: the person's id, the earlier checkpoint and why."""

    to: str
    note: str = ""


class QueryEdit(BaseModel):
    """One database's query as the person wrote it."""

    database: str
    query: str


class PlanEdit(HumanAction):
    """Body of a query plan edit: the person's id and the queries they changed or added."""

    queries: list[QueryEdit] = Field(min_length=1)


class SendBack(HumanAction):
    """Body of send-back: the person's id and what the agent should change."""

    note: str = Field(min_length=1, pattern=r"\S")


class ProtocolEdit(HumanAction):
    """Body of the scoping edit: the person's id and the edited protocol (YAML)."""

    text: str = Field(min_length=1)


class ProtocolAmend(HumanAction):
    """Body of an amendment: the person's id, the amended protocol (YAML) and why."""

    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class TalkIn(BaseModel):
    """Body of an interview turn at scoping."""

    text: str = Field(max_length=4000)
    runtime: str | None = None
    model: str | None = None
    edit: datetime | None = None
    """The time of one of the person's earlier answers: ``text`` becomes its new wording, and the
    agent replies to the change (the conversation is not rewound)."""


class ReviseIn(HumanAction):
    """Body of a revision: the person's message about the draft awaiting review."""

    text: str = Field(max_length=4000)
    runtime: str | None = None
    model: str | None = None


class UnderstandingEditIn(HumanAction):
    """Body of a change to one line of the interview's summary: its label and new value ("" removes
    it)."""

    label: str = Field(max_length=60)
    value: str = Field(max_length=400)


class RunScoping(BaseModel):
    """Body of the scoping run: like ``literate run scoping`` (question lists already uploaded)."""

    request: str = Field(default="", max_length=4000)
    question_files: list[str] = Field(default_factory=list, max_length=20)
    runtime: str | None = None
    model: str | None = None


class CheckAcceptance(HumanAction):
    """Body of going ahead after a failed blind check: the person's reason (H3-6)."""

    reason: str = Field(max_length=MAX_CHECK_REASON)


class TryCriteria(BaseModel):
    """Body of a criteria trial: like ``literate try-criteria`` (H7-2a)."""

    runtime: str | None = None
    model: str | None = None


class RunAgent(BaseModel):
    """Body of a run at a later checkpoint: like ``literate run <slug> <checkpoint>``."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None
    max_papers: int | None = Field(default=None, ge=1)
    """For ``filter`` and ``review`` only: the most papers one run tries."""


RUNNABLE = ("gather.search", "gather.snowball", "filter", "review", "synthesis")
"""Checkpoints the generic run route runs; ``scoping`` has its own route (question files)."""


class DecisionRow(BaseModel):
    """One screening decision by a person."""

    paper: str
    decision: str
    criterion: str = "manual"
    reason: str
    note: str | None = None
    """The person's own thinking on the paper (H3-4a)."""


class Decisions(HumanAction):
    """Body of ``POST /decisions``: like ``literate decide`` (one row or many)."""

    rows: list[DecisionRow] = Field(min_length=1, max_length=1000)


class GuideRuleIn(BaseModel):
    """One rule of a screening guide a person writes."""

    criterion: str
    text: str
    from_papers: list[str] = Field(default_factory=list, max_length=100)


class GuideIn(HumanAction):
    """Body of ``PUT /screening/guide``: the rules of a guide the person writes and adopts."""

    rules: list[GuideRuleIn] = Field(max_length=100)


class GuideAdoption(HumanAction):
    """Body of ``POST /screening/guide/adopt``: the version a person adopts."""

    version: int = Field(ge=1)


class CalibrationSkipIn(HumanAction):
    """Body of ``PUT /screening/calibration``: whether the person skips the calibration."""

    skip: bool = True


class ScreeningNoteIn(HumanAction):
    """Body of ``POST /screening/notes``: a person's note on the screening as a whole."""

    text: str = Field(max_length=10_000)  # the core's 2000 applies after whitespace collapses


class Confirmations(HumanAction):
    """Body of ``POST /confirmations``: like ``literate confirm``; no papers means all."""

    papers: list[str] | None = Field(default=None, max_length=1000)
    only: str | None = None


class AnswerRow(BaseModel):
    """One answer by a person: found with a quote and page, or not reported."""

    paper: str
    question: str
    found: bool = True
    answer: str = ""
    quote: str | None = None
    page: int | None = None


class Answers(HumanAction):
    """Body of ``POST /answers``: like ``literate answer --answer`` / ``--not-reported``."""

    rows: list[AnswerRow] = Field(min_length=1, max_length=1000)


class Verify(HumanAction):
    """Body of ``POST /answers/verify``: like ``literate answer --verify``."""

    paper: str
    question: str


class AbstractIn(HumanAction):
    """Body of ``PUT /papers/{paper}/abstract``: the abstract the person typed in."""

    text: str = Field(max_length=20_000)


class Note(HumanAction):
    """Body of ``PUT /notes/{paper}``: like ``literate note``."""

    text: str = Field(max_length=100_000)


MAX_UPLOAD_BYTES = 50 * 1024 * 1024
"""Largest PDF one upload request may carry."""
REPORT_FILE = "report.md"
"""The name the latest synthesis report version is listed and downloaded under."""
REPORT_MEDIA_TYPES = {
    "json": "application/json; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "bib": "application/x-bibtex; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
}


def _report_path(store: ProjectStore, name: str) -> Path | None:
    """Where a report file is (the latest report version for :data:`REPORT_FILE`), or ``None``."""
    if name == REPORT_FILE:
        versions = store.list_versions("report")
        return store.version_path("report", versions[-1]) if versions else None
    return store.report_artifact_path(name)


class ConfigIn(HumanAction):
    """Body of ``PUT /projects/{slug}/config``: the whole config; ``null`` is the default."""

    runtime: str | None = None
    model: str | None = Field(default=None, max_length=100)
    base_url: str | None = Field(default=None, max_length=300)
    databases: list[str] | None = Field(default=None, max_length=20)
    budget_usd: float | None = None


class ConnectorCheckIn(BaseModel):
    """Body of ``POST /config/connectors/check``: the databases to test; none means all."""

    names: list[str] | None = Field(default=None, max_length=20)


class LlmCheckIn(BaseModel):
    """Body of ``POST /config/llm/check``: what to check; empty is the server default."""

    runtime: str | None = None
    model: str | None = Field(default=None, max_length=100)
    base_url: str | None = Field(default=None, max_length=300)

    @field_validator("base_url", mode="before")
    @classmethod
    def _http_url(cls, value: object) -> object:
        if isinstance(value, str):
            return http_url(value.strip() or None)
        return value


class ExploreIn(BaseModel):
    """Body of the explore route: what the person said, and optionally another runtime/model."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None


class RunAgentChoice(BaseModel):
    """Body of drafting a direction: optionally another runtime or model."""

    runtime: str | None = None
    model: str | None = None


class ChatIn(BaseModel):
    """Body of a chat message."""

    text: str
    runtime: str | None = None
    model: str | None = None


class JobNotFoundError(LookupError):
    """No such job in this project (404)."""


class RecordNotFoundError(LookupError):
    """No such paper, upload or search run in this project (404)."""


class InputError(ValueError):
    """A request the API refuses as invalid input (422)."""


class _Projects:
    """Per-project job runners and the "a scoping run is in progress" flag (one local user)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runners: dict[str, JobRunner] = {}
        self._busy: set[str] = set()

    def runner(self, store: ProjectStore) -> JobRunner:
        with self._lock:
            if store.slug not in self._runners:
                self._runners[store.slug] = JobRunner(store)  # each job names its stage
            return self._runners[store.slug]

    def find(self, slug: str) -> JobRunner | None:
        with self._lock:
            return self._runners.get(slug)

    def refuse_if_busy(self, slug: str) -> None:
        """Raise if a scoping run is in progress for the project."""
        with self._lock:
            if slug in self._busy:
                raise TransitionError(f"a scoping run is in progress for {slug!r}; wait for it")

    def claim(self, slug: str) -> None:
        """Mark the project busy until :meth:`release` (call under the project's write lock)."""
        with self._lock:
            self._busy.add(slug)

    def is_busy(self, slug: str) -> bool:
        """Whether a scoping run is still in progress (its job.done may not be written yet)."""
        with self._lock:
            return slug in self._busy

    def release(self, slug: str) -> None:
        """The run is over: writes are allowed again."""
        with self._lock:
            self._busy.discard(slug)

    def close(self) -> None:
        with self._lock:
            runners = list(self._runners.values())
        for runner in runners:
            runner.close()


def create_app(
    projects_dir: Path | None = None, runtime_factory: RuntimeFactory | None = None
) -> FastAPI:
    """The API app for the projects under ``projects_dir`` (default: ``projects_root()``).

    ``runtime_factory`` builds agent runtimes (default :func:`make_runtime`); tests pass one that
    returns the fake runtime.
    """
    root = projects_dir if projects_dir is not None else projects_root()
    build_runtime: RuntimeFactory = runtime_factory or make_runtime
    projects = _Projects()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        projects.close()  # let a running scoping job finish before the process exits

    app = FastAPI(title="LITERATE", version=__version__, lifespan=lifespan)

    @app.exception_handler(ProjectNotFoundError)
    async def _not_found(request: Request, exc: ProjectNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(JobNotFoundError)
    async def _no_job(request: Request, exc: JobNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(RecordNotFoundError)
    async def _no_record(request: Request, exc: RecordNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(TransitionError)
    async def _refused(request: Request, exc: TransitionError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ProjectExistsError)
    async def _exists(request: Request, exc: ProjectExistsError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    for error in (
        AttachmentError,
        DecisionError,
        GuideError,
        AnswerError,
        UploadError,
        UnknownRecordError,
        InvalidNameError,
        UnknownBundleError,
        ProtocolError,
        QueryPlanError,
        InputError,
        AmendError,
        EditError,
    ):

        @app.exception_handler(error)
        async def _invalid(request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(StoreError)
    async def _store_failed(request: Request, exc: StoreError) -> JSONResponse:
        # a corrupt project or a disk error: not the caller's input
        return JSONResponse({"detail": str(exc)}, status_code=500)

    @app.exception_handler(BriefMissingError)
    async def _no_brief(request: Request, exc: BriefMissingError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    locks: dict[str, threading.Lock] = {}
    locks_guard = threading.Lock()

    @contextmanager
    def locked(slug: str) -> Iterator[None]:
        """Hold the project's lock without refusing while a run is in progress (status reads)."""
        with locks_guard:
            lock = locks.setdefault(slug, threading.Lock())
        with lock:
            yield

    @contextmanager
    def writing(slug: str) -> Iterator[None]:
        """Hold the project's lock for one write: check-and-append in the machine stays atomic."""
        validate_slug(slug)  # no lock is created for a name that cannot be a project
        with locks_guard:
            lock = locks.setdefault(slug, threading.Lock())
        with lock:
            projects.refuse_if_busy(slug)  # a running scoping job writes on its own thread
            yield

    def flow(slug: str) -> ProjectFlow:
        return ProjectFlow(ProjectStore.open(root, slug))

    def runtime_for(
        store: ProjectStore, name: str | None, model: str | None
    ) -> tuple[CostTracker, AgentRuntime, str | None]:
        """The tracker, runtime and model of a run: the request's, else the review's config."""
        try:
            config = load_config(store)
            name, model = resolve_agent(config, name, model)
        except ReviewConfigError as exc:
            raise InputError(str(exc)) from exc
        try:
            chosen = name or runtime_name_from_env()
            tracker = CostTracker(store, budget_usd=review_budget(config))
        except ValueError as exc:  # unknown runtime name, bad LITERATE_BUDGET_USD
            raise InputError(str(exc)) from exc
        try:
            options = runtime_options(config, chosen, model)
            return tracker, build_runtime(chosen, tracker, **options), model
        except (ValueError, RuntimeConfigError) as exc:  # no API key; bugs propagate as 500
            raise InputError(f"cannot start the {chosen} runtime: {exc}") from exc

    @app.post("/projects", status_code=201)
    def create_project(body: NewProject) -> dict[str, Any]:
        """Create a project and submit its settings for the person's approval (like ``new``)."""
        validate_slug(body.slug)  # no lock is created for a name that cannot be a project
        with writing(body.slug):
            created = ProjectFlow.create(
                root,
                body.slug,
                body.name,
                body.review_type,
                body.settings_bundle or body.review_type,
                by=API_ACTOR,
            )
            return status_view(created.store)

    @app.get("/config")
    def config() -> dict[str, Any]:
        """What this server can run with: runtimes, models, budget, connectors (no secrets)."""
        return server_config()

    @app.post("/config/connectors/check")
    async def check_connectors(body: ConnectorCheckIn | None = None) -> dict[str, Any]:
        """Run a one-record search on the named databases (default: all) and say how each went."""
        names = body.names if body is not None else None
        unknown = [n for n in names or () if n not in FACTORIES]
        if unknown:
            raise InputError(f"unknown database {', '.join(unknown)}")
        return {"connectors": await run_in_threadpool(lambda: check_all(names=names))}

    @app.post("/config/llm/check")
    async def check_llm_route(body: LlmCheckIn) -> dict[str, Any]:
        """Ask an LLM provider for its models: is the connection active, is the model there."""
        return await run_in_threadpool(check_llm, body.runtime, body.model, body.base_url)

    @app.get("/projects/{slug}/config")
    def review_config(slug: str) -> dict[str, Any]:
        """The review's runtime, model, databases and budget (``null`` is the server's default)."""
        try:
            return load_config(ProjectStore.open(root, slug)).model_dump(mode="json")
        except ReviewConfigError as exc:
            raise InputError(str(exc)) from exc

    @app.put("/projects/{slug}/config")
    def set_review_config(slug: str, body: ConfigIn) -> dict[str, Any]:
        """Replace the review's runtime, model, databases and budget; recorded as an event."""
        values = body.model_dump(exclude={"by"})
        with writing(slug):
            try:
                saved = save_config(ProjectStore.open(root, slug), values, by=body.by)
            except ReviewConfigError as exc:
                raise InputError(str(exc)) from exc
        return saved.model_dump(mode="json")

    @app.get("/projects")
    def list_projects() -> dict[str, Any]:
        """The slugs of every project."""
        return {"projects": ProjectStore.list_projects(root)}

    @app.get("/projects/{slug}")
    def status(slug: str) -> dict[str, Any]:
        """Where the project is and what it has done and spent (like ``status --json``)."""
        validate_slug(slug)  # no lock is created for a name that cannot be a project
        with locked(slug):  # building the machine may repair project.yaml: serialise it
            return status_view(ProjectStore.open(root, slug))

    @app.get("/projects/{slug}/checkpoints/{checkpoint}")
    def show(slug: str, checkpoint: str) -> dict[str, Any]:
        """The latest draft of a checkpoint (like ``show --json``)."""
        return draft_view(ProjectStore.open(root, slug), _checkpoint(checkpoint))

    @app.post("/projects/{slug}/checkpoints/{checkpoint}/approve")
    def approve(slug: str, checkpoint: str, body: HumanAction) -> dict[str, Any]:
        """Approve the checkpoint awaiting review, as a person; the only way a stage advances."""
        with writing(slug):
            project = flow(slug)  # built under the lock: it replays the log it will write to
            brief_version = project.approve(_checkpoint(checkpoint), by=body.by)
        return {
            "approved": checkpoint,
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
            "done": project.machine.is_done,
            "brief_version": brief_version,
        }

    @app.post("/projects/{slug}/checkpoints/{checkpoint}/send-back")
    def send_back(slug: str, checkpoint: str, body: SendBack) -> dict[str, Any]:
        """Send the draft awaiting review back to its agent with a note."""
        with writing(slug):
            project = flow(slug)
            project.send_back(_checkpoint(checkpoint), body.note, by=body.by)
        return {
            "sent_back": checkpoint,
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
            "note": body.note,
        }

    @app.post("/projects/{slug}/go-back")
    def go_back(slug: str, body: GoBack) -> dict[str, Any]:
        """Return the review to an earlier checkpoint, which awaits the person's review again."""
        with writing(slug):
            project = flow(slug)
            project.go_back(body.to, body.note.strip(), by=body.by)
        return {
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
        }

    @app.put("/projects/{slug}/checkpoints/scoping/protocol")
    def edit_protocol(slug: str, body: ProtocolEdit) -> dict[str, Any]:
        """Write the scoping protocol, or replace its draft, with the person's (like ``edit``)."""
        with writing(slug):
            project = flow(slug)
            version = project.edit_protocol(body.text, by=body.by)
        return {
            "edited": "scoping",
            "protocol_version": version,
            "status": project.machine.status,
        }

    @app.post("/projects/{slug}/protocol/amendments")
    def amend(slug: str, body: ProtocolAmend) -> dict[str, Any]:
        """Amend the adopted protocol after scoping is approved (like ``literate amend``)."""
        with writing(slug):
            project = flow(slug)
            amendment = amend_protocol(project, body.text, body.reason, by=body.by)
        return {
            **amendment.model_dump(mode="json"),
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
        }

    @app.get("/projects/{slug}/protocol/amendments")
    def list_amendments(slug: str) -> dict[str, Any]:
        """Every amendment of the protocol, oldest first."""
        project = flow(slug)
        return {"amendments": [a.model_dump(mode="json") for a in amendments(project.store)]}

    def start_job(
        slug: str, project: ProjectFlow, name: str, job: Any, *, stage: str
    ) -> dict[str, Any]:
        """Mark the project busy and run ``job`` on its runner, its events under ``stage``.

        Released only once the outcome is stored and ``job.done`` is written, so no write can land
        between the run and the job's own record of it.
        """
        projects.claim(slug)
        try:
            job_id = projects.runner(project.store).submit(
                name, job, on_finish=lambda _: projects.release(slug), stage=stage
            )
        except BaseException:
            projects.release(slug)
            raise
        return {"job_id": job_id}

    @app.post("/projects/{slug}/checkpoints/scoping/run", status_code=202)
    def run_scoping_job(slug: str, body: RunScoping) -> dict[str, Any]:
        """Start the scoping agent as a background job; follow it with the job route or events.

        Every check runs under the project's write lock, before anything is written; the project
        is then marked busy until the job ends, so no other write can interleave with the run.
        """
        with writing(slug):
            project = flow(slug)
            machine = project.machine
            if machine.current_checkpoint != "scoping" or machine.status in (
                "awaiting_review",
                "approved",
            ):
                raise TransitionError(
                    f"cannot run scoping: the project is at {machine.current_checkpoint} "
                    f"({machine.status})"
                )
            load_question_lists(project, body.question_files)  # 422 before anything is written
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                outcome = run_scoping(
                    project,
                    runtime,
                    tracker,
                    question_files=body.question_files,
                    request=body.request,
                    model=model,
                )
                return outcome.model_dump()

            return start_job(slug, project, "run scoping", job, stage="scoping")

    @app.post("/projects/{slug}/checkpoints/scoping/talk")
    def talk(slug: str, body: TalkIn) -> dict[str, Any]:
        """One interview turn before the draft: the reply, the summary so far, and ``ready``."""
        if not body.text.strip():
            raise InputError("a message must not be blank")
        with writing(slug):  # the turn writes the chat, events and costs
            project = flow(slug)
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)
            reply = scoping_interview(
                project, runtime, tracker, body.text, edit=body.edit, model=model
            )
        return reply.model_dump(mode="json")

    @app.post("/projects/{slug}/checkpoints/scoping/open")
    def open_scoping_chat(slug: str) -> dict[str, Any]:
        """Post the interview's opening messages if the scoping chat has not started (no model
        call); ``opened`` says whether they were posted now, and calling again changes nothing."""
        with writing(slug):
            posted = open_interview(flow(slug))
        return {"opened": posted is not None, "messages": list(posted or ())}

    @app.post("/projects/{slug}/checkpoints/scoping/confirm")
    def confirm_scoping_answer(slug: str) -> dict[str, Any]:
        """The person agrees with the agent's restatement of their answer: the held question is
        posted (no model call). ``question`` is ``None`` when none was held; nothing changes."""
        with writing(slug):
            question = confirm_answer(flow(slug))
        return {"question": question}

    @app.get("/projects/{slug}/checkpoints/scoping/understanding")
    def understanding(slug: str) -> dict[str, Any]:
        """What the scoping agent has understood in the interview, whether it can draft, and how
        many questions it has asked of how many it may ask now."""
        store = ProjectStore.open(root, slug)
        return {
            "understanding": [i.model_dump() for i in latest_understanding(store)],
            "ready": interview_ready(store),
            # the agent restated the last answer and holds its next question for the person's yes
            "pending": pending_question(store) is not None,
            "questions_asked": questions_asked(store),
            "question_limit": question_limit(store),
        }

    @app.put("/projects/{slug}/checkpoints/scoping/understanding")
    def edit_scoping_understanding(slug: str, body: UnderstandingEditIn) -> dict[str, Any]:
        """The person changes, adds or (with an empty value) removes one line of the summary; the
        agent keeps it as they wrote it. Returns the new summary."""
        with writing(slug):
            try:
                items = edit_understanding(flow(slug), body.label, body.value, by=body.by)
            except ValueError as err:
                raise InputError(str(err)) from err
        return {"understanding": [i.model_dump() for i in items]}

    @app.post("/projects/{slug}/checkpoints/scoping/revise", status_code=202)
    def revise_job(slug: str, body: ReviseIn) -> dict[str, Any]:
        """Revise the draft awaiting review from the person's message, as a background job: the
        draft is sent back with the message as the note (now), then drafted again (the job)."""
        if not body.text.strip():
            raise InputError("say what should change")
        with writing(slug):
            project = flow(slug)
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)
            start_revision(project, body.text, body.by)

            def job() -> dict[str, Any]:
                return run_scoping(
                    project, runtime, tracker, request=body.text, model=model
                ).model_dump()

            return start_job(slug, project, "revise scoping", job, stage="scoping")

    @app.post("/projects/{slug}/checkpoints/scoping/explore", status_code=202)
    def explore_job(slug: str, body: ExploreIn) -> dict[str, Any]:
        """Propose directions with pilot searches, as a background job; the stage does not move."""
        with writing(slug):
            project = flow(slug)
            machine = project.machine
            if machine.current_checkpoint != "scoping":
                raise TransitionError(
                    f"directions are explored at scoping; the project is at "
                    f"{machine.current_checkpoint} ({machine.status})"
                )
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                return explore_scoping(
                    project, runtime, tracker, request=body.request, model=model
                ).model_dump()

            return start_job(slug, project, "explore scoping", job, stage="scoping")

    @app.get("/projects/{slug}/checkpoints/scoping/directions")
    def directions(slug: str) -> dict[str, Any]:
        """The latest directions (``version`` is ``null`` when none were explored yet)."""
        latest = ProjectStore.open(root, slug).read_latest("directions")
        if latest is None:
            return {"version": None, "directions": []}
        try:
            parsed = directions_from_yaml(latest[1])
        except DirectionsError as exc:
            raise InputError(str(exc)) from exc
        return {"version": latest[0], **parsed.model_dump(mode="json")}

    @app.post("/projects/{slug}/checkpoints/scoping/directions/{direction}/draft", status_code=202)
    def draft_direction(slug: str, direction: str, body: RunAgentChoice) -> dict[str, Any]:
        """Draft the protocol for one of the latest directions: a scoping run with it as request."""
        with writing(slug):
            project = flow(slug)
            machine = project.machine
            if machine.current_checkpoint != "scoping" or machine.status in (
                "awaiting_review",
                "approved",
            ):
                raise TransitionError(
                    f"cannot draft scoping: the project is at {machine.current_checkpoint} "
                    f"({machine.status}); send the draft back first"
                )
            latest = project.store.read_latest("directions")
            try:
                chosen = (
                    next(
                        (
                            d
                            for d in directions_from_yaml(latest[1]).directions
                            if d.id == direction
                        ),
                        None,
                    )
                    if latest is not None
                    else None
                )
            except DirectionsError as exc:
                raise InputError(str(exc)) from exc
            if chosen is None:
                raise RecordNotFoundError(f"no direction {direction!r} in the latest directions")
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)
            request = draft_request(chosen)

            def job() -> dict[str, Any]:
                return run_scoping(
                    project, runtime, tracker, request=request, model=model
                ).model_dump()

            return start_job(slug, project, "run scoping", job, stage="scoping")

    @app.post("/projects/{slug}/checkpoints/scoping/criteria-trial", status_code=202)
    def criteria_trial_job(slug: str, body: TryCriteria) -> dict[str, Any]:
        """Try the draft's criteria on the library's papers as a background job (H7-2a).

        Refused before anything is written: 422 for an empty library, 409 unless a scoping draft
        with criteria awaits review.
        """
        with writing(slug):
            project = flow(slug)
            if not project.store.list_papers():
                raise InputError("the library is empty: upload your papers to try the criteria")
            check_trial(project)
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                return try_criteria(project, runtime, tracker, model=model).model_dump(mode="json")

            return start_job(slug, project, "try the criteria", job, stage="scoping")

    @app.get("/projects/{slug}/checkpoints/scoping/criteria-trial")
    def criteria_trial(slug: str) -> dict[str, Any] | None:
        """The latest criteria trial and whether it tried the latest draft; ``null`` if none."""
        view = latest_criteria_trial(flow(slug).store)
        return None if view is None else view.model_dump(mode="json")

    @app.post("/projects/{slug}/checkpoints/scoping/suggestions/{suggestion}/accept")
    def accept_suggestion_route(slug: str, suggestion: str, body: HumanAction) -> dict[str, Any]:
        """Move one suggestion into the draft awaiting review, as the person's new version."""
        with writing(slug):
            project = flow(slug)
            version = accept_suggestion(project, suggestion, by=body.by)
        return {"protocol_version": version, "status": project.machine.status}

    @app.post("/projects/{slug}/checkpoints/gather.search/approve-queries")
    def approve_queries(slug: str, body: HumanAction) -> dict[str, Any]:
        """Approve the latest query plan so its queries run (the first gather.search review)."""
        with writing(slug):
            project = flow(slug)
            version = project.approve_queries(by=body.by)
        return {
            "approved_plan": version,
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
        }

    @app.put("/projects/{slug}/checkpoints/gather.search/plan", status_code=202)
    def edit_plan(slug: str, body: PlanEdit) -> dict[str, Any]:
        """Put the person's queries into the plan awaiting review, as a background job: each query
        is checked again on its database (no LLM), then stored as a new plan version. Refusals
        (wrong state, unknown database, empty query, not a person) come before the job."""
        queries = {q.database: q.query for q in body.queries}
        if len(queries) != len(body.queries):
            raise InputError("one query per database")
        with writing(slug):
            project = flow(slug)
            try:
                prepare_plan_edit(project, queries, body.by)
            except ApprovalError as exc:  # a non-person id is a bad input (422)
                raise InputError(str(exc)) from exc

            def job() -> dict[str, Any]:
                return {"plan_version": edit_query_plan(project, queries, body.by)}

            return start_job(slug, project, "edit queries", job, stage="gather.search")

    @app.post("/projects/{slug}/checkpoints/{checkpoint}/run", status_code=202)
    def run_agent_job(slug: str, checkpoint: str, body: RunAgent) -> dict[str, Any]:
        """Run a later checkpoint's agent (or the approved queries) as a background job.

        Checks run under the write lock before anything is written, as for scoping.
        """
        checkpoint = _checkpoint(checkpoint)
        if checkpoint == "scoping":  # defensive: the scoping route is registered first
            raise InputError("run scoping with POST /projects/{slug}/checkpoints/scoping/run")
        if checkpoint not in RUNNABLE:
            raise InputError(f"{checkpoint} has no agent to run; a person completes it")
        with writing(slug):
            project = flow(slug)  # 404 for an unknown project, before input checks
            require_searching(checkpoint)
            if body.max_papers is not None and checkpoint not in ("filter", "review"):
                raise InputError("max_papers is for filter and review only")
            machine = project.machine
            # "approved" cannot match here (approval moves the project on); kept as a guard
            if machine.current_checkpoint != checkpoint or machine.status in (
                "awaiting_review",
                "approved",
            ):
                raise TransitionError(
                    f"cannot run {checkpoint}: the project is at {machine.current_checkpoint} "
                    f"({machine.status})"
                )
            if checkpoint == "gather.search" and queries_ready(project):
                if body.request or body.runtime or body.model:
                    raise InputError(
                        "the approved queries run without a model; request, runtime and model "
                        "are for drafting a plan"
                    )
                return start_job(
                    slug,
                    project,
                    "run gather.search",
                    lambda: run_searches(project).model_dump(),
                    stage=checkpoint,
                )
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                kw: dict[str, Any] = {"request": body.request, "model": model}
                if checkpoint == "gather.search":
                    return run_query_agent(project, runtime, tracker, **kw).model_dump()
                if checkpoint == "gather.snowball":
                    return run_snowball(project, runtime, tracker, **kw).model_dump()
                if checkpoint == "filter":
                    outcome = run_filter(
                        project, runtime, tracker, max_papers=body.max_papers, **kw
                    )
                    return outcome.model_dump()
                if checkpoint == "review":
                    return run_review(
                        project, runtime, tracker, max_papers=body.max_papers, **kw
                    ).model_dump()
                return run_synthesis(project, runtime, tracker, **kw).model_dump()

            return start_job(slug, project, f"run {checkpoint}", job, stage=checkpoint)

    @app.put("/projects/{slug}/files/{name}")
    async def upload(slug: str, name: str, by: str, request: Request) -> dict[str, Any]:
        """Upload one PDF (the raw request body) and ingest it, like ``literate upload``.

        A declared ``Content-Length`` over the cap is refused before anything is read, and the
        body is read in chunks that stop once the cap is passed.
        """
        too_big = f"the upload is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB"
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
            raise InputError(too_big)
        buffer = bytearray()
        async for chunk in request.stream():
            buffer += chunk
            if len(buffer) > MAX_UPLOAD_BYTES:
                raise InputError(too_big)
        data = bytes(buffer)
        if not data:
            raise InputError("the upload is empty")
        if not data.startswith(b"%PDF"):
            raise InputError(f"{name} is not a PDF")
        return await run_in_threadpool(_upload, slug, name, data, by)

    def _upload(slug: str, name: str, data: bytes, by: str) -> dict[str, Any]:
        with writing(slug):
            project = flow(slug)
            try:
                report = upload_data(project, [(name, data)], by=by)
            except ApprovalError as exc:  # a non-person id is a bad input here, as on every
                raise UploadError(str(exc)) from exc  # other person's route (422)
        return {
            **report.model_dump(mode="json"),
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
        }

    @app.get("/projects/{slug}/attachments")
    def attachments(slug: str) -> dict[str, Any]:
        """The person's own documents for scoping, with the size of their text."""
        store = ProjectStore.open(root, slug)
        return {"attachments": [a.model_dump() for a in list_attachments(store)]}

    @app.put("/projects/{slug}/attachments/{name}")
    async def attach(slug: str, name: str, by: str, request: Request) -> dict[str, Any]:
        """Attach one document (the raw request body): PDF, .docx, .txt or .md. Its text is
        extracted now; a file without text is refused. Never added to the library."""
        too_big = f"{name} is larger than {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB"
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_ATTACHMENT_BYTES:
            raise InputError(too_big)
        buffer = bytearray()
        async for chunk in request.stream():
            buffer += chunk
            if len(buffer) > MAX_ATTACHMENT_BYTES:
                raise InputError(too_big)
        data = bytes(buffer)

        def save() -> dict[str, Any]:
            with writing(slug):
                return add_attachment(ProjectStore.open(root, slug), name, data, by=by).model_dump()

        return await run_in_threadpool(save)

    @app.delete("/projects/{slug}/attachments/{name}")
    def detach(slug: str, name: str, by: str) -> dict[str, Any]:
        """Remove an attachment; the agents no longer see it."""
        with writing(slug):
            store = ProjectStore.open(root, slug)
            try:
                removed = remove_attachment(store, name, by=by)
            except UnknownRecordError as exc:
                raise RecordNotFoundError(str(exc)) from exc
        return {"removed": removed}

    @app.post("/projects/{slug}/decisions")
    def decide(slug: str, body: Decisions) -> dict[str, Any]:
        """Record a person's screening decisions, like ``literate decide``."""
        rows = [(r.paper, r.decision, r.criterion, r.reason) for r in body.rows]
        notes = [r.note for r in body.rows]
        with writing(slug):
            decisions = flow(slug).decide(rows, by=body.by, notes=notes)
        return {"recorded": [d.model_dump(mode="json") for d in decisions]}

    @app.get("/projects/{slug}/screening/guide")
    def screening_guide(slug: str) -> dict[str, Any]:
        """The adopted screening guide (``null`` for none) and every version's number."""
        store = ProjectStore.open(root, slug)
        current = adopted_guide(store)
        return {
            "adopted": (
                {"version": current.version, **current.guide.model_dump(mode="json")}
                if current
                else None
            ),
            "versions": store.list_versions("guide"),
        }

    @app.get("/projects/{slug}/screening/guide/{version}")
    def screening_guide_version(slug: str, version: int) -> dict[str, Any]:
        """One screening guide version and its YAML."""
        store = ProjectStore.open(root, slug)
        try:
            guide = read_guide(store, version)
        except GuideNotFoundError as exc:
            raise RecordNotFoundError(str(exc)) from exc
        return {"version": version, **guide.model_dump(mode="json"), "yaml": guide_to_yaml(guide)}

    @app.post("/projects/{slug}/screening/guide/draft", status_code=202)
    def draft_screening_guide(slug: str, body: RunAgent) -> dict[str, Any]:
        """The guide agent drafts a guide from the person's screening, as a job (H3-4b).

        The draft is the next version, not adopted. Refused (409) away from ``filter``, without an
        adopted protocol, or before any person's decision; nothing is written then.
        """
        with writing(slug):
            project = flow(slug)
            if body.max_papers is not None:
                raise InputError("max_papers is for filter and review only")
            check_draft(project)
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                outcome = draft_guide(project, runtime, tracker, request=body.request, model=model)
                return outcome.model_dump()

            return start_job(slug, project, "draft the screening guide", job, stage="filter")

    @app.post("/projects/{slug}/screening/check/accept")
    def accept_blind_check(slug: str, body: CheckAcceptance) -> dict[str, Any]:
        """A person goes ahead after a failed blind check, with a reason the checklist reports.
        409 without a failed check; 422 for a blank or overlong reason."""
        with writing(slug):
            store = ProjectStore.open(root, slug)
            try:
                check = accept_check(store, body.reason, by=body.by)
            except ValueError as exc:
                raise InputError(str(exc)) from exc
        return check.model_dump(mode="json")

    @app.get("/projects/{slug}/screening/overturns")
    def screening_overturns(slug: str) -> dict[str, Any]:
        """The person's overturns of the agent, how many a new guide draft has not seen, and how
        many agent decisions a re-screen with the adopted guide would change (H3-7)."""
        store = ProjectStore.open(root, slug)
        return {
            "overturns": [o.model_dump(mode="json") for o in overturns(store)],
            "since_guide": len(overturns_since_guide(store)),
            "batch": OVERTURN_BATCH,
            "stale": len(stale_decisions(store)),
        }

    @app.post("/projects/{slug}/screening/rescreen", status_code=202)
    def rescreen_job(slug: str, body: HumanAction) -> dict[str, Any]:
        """Re-screen the agent's own decisions made under an older guide, as a job (H3-7).
        Refused (409/422) before anything is written, as ``check_rescreen``."""
        with writing(slug):
            project = flow(slug)
            try:
                check_rescreen(project, body.by)
            except DecisionError as exc:
                raise InputError(str(exc)) from exc
            tracker, runtime, model = runtime_for(project.store, None, None)

            def job() -> dict[str, Any]:
                outcome = rescreen_with_guide(project, runtime, tracker, body.by, model=model)
                return outcome.model_dump()

            return start_job(slug, project, "re-screen with the guide", job, stage="filter")

    @app.get("/projects/{slug}/screening/rounds")
    def screening_rounds(slug: str) -> dict[str, Any]:
        """The learning rounds, the sample, whether the next can start, and the disagreements on
        labelled papers; never a pool verdict on an unlabelled paper (H3-5b, rule 5)."""
        return rounds_view(flow(slug)).model_dump(mode="json")

    @app.post("/projects/{slug}/screening/rounds", status_code=202)
    def start_screening_round(slug: str, body: RunAgent) -> dict[str, Any]:
        """Start the next learning round as a job: the agent tries a pool, the least sure are
        chosen. Refused (409) before anything is written, as ``check_round``."""
        with writing(slug):
            project = flow(slug)
            if body.max_papers is not None or body.request:
                raise InputError("a learning round takes only runtime and model")
            check_round(project)
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                return start_next_round(project, runtime, tracker, model=model).model_dump()

            return start_job(slug, project, "start a learning round", job, stage="filter")

    @app.put("/projects/{slug}/screening/guide")
    def put_screening_guide(slug: str, body: GuideIn) -> dict[str, Any]:
        """A person writes a screening guide; it is written as the next version and adopted."""
        with writing(slug):
            store = ProjectStore.open(root, slug)
            version = write_guide(store, [r.model_dump() for r in body.rules], by=body.by)
            guide = read_guide(store, version)
        return {"version": version, **guide.model_dump(mode="json")}

    @app.post("/projects/{slug}/screening/guide/adopt")
    def adopt_screening_guide(slug: str, body: GuideAdoption) -> dict[str, Any]:
        """A person adopts an existing screening guide version (404 for a missing one)."""
        with writing(slug):
            store = ProjectStore.open(root, slug)
            try:
                guide = adopt_guide(store, body.version, by=body.by)
            except GuideNotFoundError as exc:
                raise RecordNotFoundError(str(exc)) from exc
        return {"version": body.version, **guide.model_dump(mode="json")}

    @app.get("/projects/{slug}/screening/notes")
    def get_screening_notes(slug: str) -> dict[str, Any]:
        """The people's general screening notes, oldest first."""
        notes = screening_notes(ProjectStore.open(root, slug))
        return {"notes": [n.model_dump(mode="json") for n in notes]}

    @app.put("/projects/{slug}/screening/calibration")
    def skip_calibration(slug: str, body: CalibrationSkipIn) -> dict[str, Any]:
        """Let the filter agent screen without a calibration (``skip``), or take that back."""
        with writing(slug):
            flow(slug).skip_calibration(body.by, skip=body.skip)
        return {"skipped": body.skip}

    @app.post("/projects/{slug}/screening/notes")
    def post_screening_note(slug: str, body: ScreeningNoteIn) -> dict[str, Any]:
        """A person adds a note on the screening as a whole."""
        with writing(slug):
            note = add_screening_note(ProjectStore.open(root, slug), body.text, by=body.by)
        return {"note": note.model_dump(mode="json")}

    @app.post("/projects/{slug}/confirmations")
    def confirm(slug: str, body: Confirmations) -> dict[str, Any]:
        """Confirm the agent's current decisions as the person's, like ``literate confirm``."""
        with writing(slug):
            records, skipped = flow(slug).confirm(body.papers, by=body.by, only=body.only)
        return {"confirmed": [d.model_dump(mode="json") for d in records], "skipped": skipped}

    @app.post("/projects/{slug}/checkpoints/{checkpoint}/submit")
    def submit_manual(slug: str, checkpoint: str, body: HumanAction) -> dict[str, Any]:
        """Submit ``filter`` or ``review`` done by people alone, or ``gather.upload`` with the
        papers already in the library, like ``literate submit``."""
        checkpoint = _checkpoint(checkpoint)
        if checkpoint not in ("filter", "review", "gather.upload"):
            raise InputError(
                f"only filter, review and gather.upload are submitted by hand, not {checkpoint}"
            )
        with writing(slug):
            project = flow(slug)
            if checkpoint == "gather.upload":
                try:
                    report = submit_library(project, by=body.by)
                except ApprovalError as exc:  # a non-person id is a bad input (422), as on upload
                    raise UploadError(str(exc)) from exc
                summary = library_summary(report.library_size)
            elif checkpoint == "filter":
                summary = project.submit_manual_filter(by=body.by)
            else:
                summary = project.submit_manual_review(by=body.by)
        return {"summary": summary, "status": project.machine.status}

    @app.post("/projects/{slug}/answers")
    def answer(slug: str, body: Answers) -> dict[str, Any]:
        """Record a person's own answers (quote-checked), like ``literate answer``."""
        rows = [(r.paper, r.question, r.found, r.answer, r.quote, r.page) for r in body.rows]
        with writing(slug):
            answers = flow(slug).answer(rows, by=body.by)
        return {"recorded": [a.model_dump(mode="json") for a in answers]}

    @app.post("/projects/{slug}/answers/verify")
    def verify(slug: str, body: Verify) -> dict[str, Any]:
        """Verify the agent's current answer as the person's, like ``literate answer --verify``."""
        with writing(slug):
            record = flow(slug).verify(body.paper, body.question, by=body.by)
        return {"recorded": record.model_dump(mode="json")}

    @app.get("/projects/{slug}/notes/{paper}")
    def read_note(slug: str, paper: str) -> dict[str, Any]:
        """The person's note for ``paper`` (``text`` is null when there is none)."""
        store = ProjectStore.open(root, slug)
        paper_of(store, paper)  # 404 for a paper not in the library
        return {"paper_id": paper, "text": store.read_note(paper)}

    @app.put("/projects/{slug}/notes/{paper}")
    def note(slug: str, paper: str, body: Note) -> dict[str, Any]:
        """Write the person's note for ``paper``, like ``literate note``."""
        with writing(slug):
            flow(slug).write_note(paper, body.text, by=body.by)
        return {"paper_id": paper, "note": f"notes/{paper}.md"}

    @app.post("/projects/{slug}/export")
    def export(slug: str) -> dict[str, Any]:
        """Write the PRISMA counts and diagram, BibTeX and CSV tables (``literate export``)."""
        with writing(slug):
            files, counts = export_all(ProjectStore.open(root, slug))
        return {"files": [f"reports/{f}" for f in files], "prisma": counts.model_dump(mode="json")}

    @app.get("/projects/{slug}/insights")
    def project_insights(slug: str) -> dict[str, Any]:
        """The papers' flow and chart counts, each with the papers behind it (read-only)."""
        return insights(ProjectStore.open(root, slug)).model_dump(mode="json")

    @app.get("/projects/{slug}/reports")
    def list_reports(slug: str) -> dict[str, Any]:
        """The export files and the latest synthesis report (``report.md``), each with whether it
        has been written, its size and when."""
        store = ProjectStore.open(root, slug)
        files = []
        for name in (*EXPORT_FILES, REPORT_FILE):
            path = _report_path(store, name)
            stat = path.stat() if path is not None else None
            files.append(
                {
                    "name": name,
                    "exists": stat is not None,
                    "bytes": stat.st_size if stat is not None else None,
                    "modified": (
                        datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
                        if stat is not None
                        else None
                    ),
                }
            )
        latest = store.list_versions("report")
        return {"files": files, "report_version": latest[-1] if latest else None}

    @app.get("/projects/{slug}/reports/{name}")
    def download_report(slug: str, name: str) -> Response:
        """One export file, or ``report.md`` (the latest synthesis report), as a download."""
        if name not in (*EXPORT_FILES, REPORT_FILE):
            raise RecordNotFoundError(f"no report file {name!r}")
        path = _report_path(ProjectStore.open(root, slug), name)
        if path is None:
            raise RecordNotFoundError(f"{name} has not been written yet; export first")
        filename = f"{slug}-{name}"
        return Response(
            content=path.read_bytes(),
            media_type=REPORT_MEDIA_TYPES[name.rsplit(".", 1)[-1]],
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/projects/{slug}/merges")
    def retry_merges(slug: str, body: HumanAction) -> dict[str, Any]:
        """Retry library merges that failed after an approval, like ``literate merge``."""
        with writing(slug):  # refused while a job is running
            outcomes = flow(slug).retry_merges(by=body.by)
        return {
            "merges": [{"key": k, "version": v, "merged": ok} for k, v, ok in outcomes],
        }

    def paper_of(store: ProjectStore, paper_id: str) -> PaperRecord:
        validate_id(paper_id, "paper id")  # 422 for a name that cannot be a paper
        if not store.has_paper(paper_id):
            raise RecordNotFoundError(f"no paper {paper_id!r} in {store.slug}")
        return store.read_paper(paper_id)

    @app.get("/projects/{slug}/papers")
    def list_papers(slug: str) -> dict[str, Any]:
        """Every paper in the library, without abstracts (the viewer asks for one paper)."""
        store = ProjectStore.open(root, slug)
        papers = [store.read_paper(paper_id) for paper_id in store.list_papers()]
        return {"papers": [paper_summary(p) for p in papers]}

    @app.get("/projects/{slug}/papers/{paper_id}")
    def get_paper(slug: str, paper_id: str) -> dict[str, Any]:
        """One paper's whole record, and whether it has a PDF and page text to show."""
        paper = paper_of(ProjectStore.open(root, slug), paper_id)
        return {**paper.model_dump(mode="json"), **paper_summary(paper)}

    @app.put("/projects/{slug}/papers/{paper_id}/abstract")
    def set_abstract(slug: str, paper_id: str, body: AbstractIn) -> dict[str, Any]:
        """Put in the abstract of a paper whose record has none (or correct one), with the
        person's name recorded; returns the paper's whole record, as ``GET`` does."""
        validate_id(paper_id, "paper id")
        with writing(slug):
            paper = flow(slug).set_abstract(paper_id, body.text, by=body.by)
        return {**paper.model_dump(mode="json"), **paper_summary(paper)}

    @app.get("/projects/{slug}/papers/{paper_id}/pdf")
    def get_paper_pdf(slug: str, paper_id: str) -> FileResponse:
        """The uploaded PDF of a paper, shown inline in the browser."""
        store = ProjectStore.open(root, slug)
        paper = paper_of(store, paper_id)
        if paper.file is None:
            raise RecordNotFoundError(f"{paper_id} has no uploaded PDF")
        try:
            path = store.file_path(paper.file)
        except UnknownRecordError as exc:
            raise RecordNotFoundError(str(exc)) from exc
        return FileResponse(
            path,
            media_type="application/pdf",
            content_disposition_type="inline",
            filename=path.name,
        )

    @app.get("/projects/{slug}/papers/{paper_id}/pages")
    def get_paper_pages(slug: str, paper_id: str) -> dict[str, Any]:
        """The page-numbered text extracted from a paper's PDF."""
        store = ProjectStore.open(root, slug)
        paper = paper_of(store, paper_id)
        if paper.text_path is None:
            raise RecordNotFoundError(f"{paper_id} has no extracted text")
        try:
            pages = store.read_pages(paper_id)
        except UnknownRecordError as exc:  # text_path set but the file is gone
            raise RecordNotFoundError(str(exc)) from exc
        return {"paper_id": paper_id, "pages": [p.model_dump() for p in pages]}

    @app.get("/projects/{slug}/searches/{run_id}")
    def get_search_run(slug: str, run_id: str) -> dict[str, Any]:
        """One search or citation lookup with the records the database returned."""
        store = ProjectStore.open(root, slug)
        validate_id(run_id, "search run id")
        try:
            run = store.read_search_run(run_id)
        except UnknownRecordError as exc:
            raise RecordNotFoundError(str(exc)) from exc
        return run.model_dump(mode="json")

    @app.get("/projects/{slug}/jobs/{job_id}")
    def job_status(slug: str, job_id: str) -> dict[str, Any]:
        """A job's state (``running``, ``done`` or ``failed``) and, once finished, its result."""
        ProjectStore.open(root, slug)  # 404 for an unknown project
        runner = projects.find(slug)
        try:
            if runner is None:
                raise KeyError(job_id)
            outcome = runner.outcome(job_id)
        except KeyError:
            raise JobNotFoundError(f"no job {job_id!r} in project {slug!r}") from None
        if outcome is None or projects.is_busy(slug):
            # "done" only once the project accepts writes again, so a UI that waits for it can
            # act at once; the outcome is stored a moment before job.done and the release
            return {"job_id": job_id, "state": "running"}
        return {
            "job_id": job_id,
            "state": "done" if outcome.ok else "failed",
            "result": outcome.result,
            "error": outcome.error,
        }

    @app.post("/projects/{slug}/chat")
    def chat(slug: str, body: ChatIn) -> dict[str, Any]:
        """One chat turn: the reply and any proposed command (a failed turn is ``ok: false``)."""
        if not body.text.strip() or len(body.text) > MAX_MESSAGE:  # before a runtime is built
            raise InputError(f"a chat message must be 1 to {MAX_MESSAGE} characters, not blank")
        with writing(slug):  # the turn writes the chat, events and costs
            project = flow(slug)
            tracker, runtime, model = runtime_for(project.store, body.runtime, body.model)
            reply = chat_turn(project, runtime, tracker, body.text, model=model)
        return {
            "ok": reply.ok,
            "reply": reply.reply,
            "proposed": reply.action.model_dump() if reply.action is not None else None,
            "stop_reason": reply.stop_reason,
            "reason": reply.reason,
            "cost_usd": reply.cost_usd,
        }

    @app.get("/projects/{slug}/chat")
    def chat_history(slug: str, limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        """The most recent chat messages, oldest first; an answer the person changed shows its
        new wording, with ``edited_from`` its first."""
        messages = chat_view(ProjectStore.open(root, slug))[-limit:]
        return {"messages": [m.model_dump(mode="json") for m in messages]}

    @app.get("/projects/{slug}/events")
    def events(
        slug: str,
        after: int | None = Query(default=None, ge=0),
        follow: bool = True,
        new_only: bool = False,
        last_event_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        """Every event as server-sent events, then new ones as they are recorded.

        Where to start: after line ``after``; else after ``Last-Event-ID`` (what a browser sends
        when it reconnects, so nothing is missed); else, with ``new_only``, after the lines already
        there when the request arrives (a UI that has just loaded the current state); else line 1.
        """
        store = ProjectStore.open(root, slug)  # 404 before the stream starts
        start = after
        if start is None and last_event_id is not None:
            try:
                start = max(0, int(last_event_id))
            except ValueError:
                start = None  # an id this server never sent: fall through
        if start is None and new_only:
            start = _line_count(store.path / "events.jsonl")
        return StreamingResponse(
            _event_stream(store.path / "events.jsonl", start or 0, follow),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    return app


def status_view(store: ProjectStore) -> dict[str, Any]:
    """The facts of ``literate status --json``."""
    machine = StageMachine(store)
    return {
        "slug": store.slug,
        "name": store.meta.name,
        "review_type": store.meta.review_type,
        "settings_bundle": store.meta.settings_bundle,
        "protocol_version": store.meta.protocol_version,
        "checkpoint": machine.current_checkpoint,
        "status": machine.status,
        "done": machine.is_done,
        "papers": len(store.list_papers()),
        "decisions": len(store.read("decisions")),
        "answers": len(store.read("answers")),
        "spent_usd": sum(c.usd for c in store.read("costs")),
        "send_back_notes": machine.send_back_notes(machine.current_checkpoint),
        "failure_reason": machine.failure_reason(),
        "search": searching_enabled(),
        "failed_merges": [
            f"{key} {version}" for key, version in ProjectFlow(store).pending_merges()
        ],
    }


def paper_summary(paper: PaperRecord) -> dict[str, Any]:
    """What a list of papers shows, and what the viewer can open for one."""
    return {
        "id": paper.id,
        "title": paper.title,
        "authors": paper.authors,
        "year": paper.year,
        "venue": paper.venue,
        "doi": paper.doi,
        "source": paper.source,
        "found_via": paper.found_via,
        "pages": paper.page_count,
        "has_pdf": paper.file is not None,
        "has_text": paper.text_path is not None,
        "has_abstract": bool(paper.abstract and paper.abstract.strip()),
        "url": paper.url,
        "pdf_url": paper.pdf_url,
    }


def draft_view(store: ProjectStore, checkpoint: str) -> dict[str, Any]:
    """The facts of ``literate show --json`` for ``checkpoint`` (:func:`checkpoint_view`)."""
    return checkpoint_view(store, checkpoint).facts


def _checkpoint(name: str) -> str:
    if not is_checkpoint(name) or name == "done":
        expected = ", ".join(c for c in CHECKPOINTS if c != "done")
        raise InvalidNameError(f"unknown checkpoint {name!r}; expected one of {expected}")
    return name


def _line_count(path: Path) -> int:
    """Complete lines in ``path`` now (a line still being written is not counted)."""
    if not path.exists():
        return 0
    with path.open("rb") as handle:
        return handle.read().count(b"\n")


def _sse(index: int, line: str) -> str:
    try:
        kind = str(json.loads(line).get("kind", "event"))
    except (json.JSONDecodeError, AttributeError):
        kind = "event"
    return f"id: {index}\nevent: {kind}\ndata: {line}\n\n"


async def _event_stream(path: Path, after: int, follow: bool) -> AsyncIterator[str]:
    """Lines of ``events.jsonl`` after line ``after`` (ids are 1-based line numbers), then new ones.

    The file is read as bytes and only complete lines are decoded, so a poll that lands in the
    middle of a write (even inside a multi-byte character) just waits for the rest. Blank lines
    keep their number but are not sent. With ``follow`` false the stream ends after the lines
    already there; with it, a ``ping`` goes out after ``HEARTBEAT_SECONDS`` without a line.
    """
    line_number = 0
    offset = 0
    pending = b""
    quiet = 0.0
    while True:
        if path.exists():
            with path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read()
                offset = handle.tell()
            *complete, pending = (pending + chunk).split(b"\n")
            for raw in complete:
                line_number += 1
                line = raw.decode("utf-8", errors="replace")
                if line_number > after and line.strip():
                    quiet = 0.0
                    yield _sse(line_number, line)
        if not follow:
            return
        if quiet >= HEARTBEAT_SECONDS:
            quiet = 0.0
            yield PING
        await asyncio.sleep(POLL_SECONDS)
        quiet += POLL_SECONDS
