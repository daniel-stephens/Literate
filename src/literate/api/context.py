"""What an API route gets from its server, for the FastAPI app and the Django server alike.

Each H8 track keeps its FastAPI endpoints in its own module under ``literate.api`` with a
``router(ctx: ApiContext) -> APIRouter`` function, listed in :data:`ROUTER_MODULES` (H8-0, contract
C10). The Django server (SPEC §3.10, H10-4) builds the same :class:`ApiContext` over the Postgres
store, so a route's logic reads the same in both. Nothing here imports a web framework: the
errors a route raises are plain exceptions, and :data:`ERROR_STATUS` says which status each one
answers with, in both servers.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from literate.core.amend import AmendError
from literate.core.answers import AnswerError
from literate.core.attachments import AttachmentError
from literate.core.brief import BriefMissingError
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.guide import GuideError
from literate.core.jobs import JobEnv, JobRunner, job_args, job_kinds, run_job
from literate.core.machine import TransitionError
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import ProtocolError
from literate.core.queryplan import QueryPlanError
from literate.core.review_config import (
    ReviewConfigError,
    load_config,
    resolve_agent,
    review_budget,
    runtime_options,
)
from literate.core.review_types import UnknownBundleError
from literate.core.store import (
    ProjectExistsError,
    ProjectNotFoundError,
    ProjectStore,
    StoreError,
    UnknownRecordError,
    UnstorableValueError,
)
from literate.core.store_api import Store
from literate.ingest.upload import UploadError
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.select import runtime_name_from_env

ROUTER_MODULES: tuple[str, ...] = (
    "literate.api.appraisal",  # H8-5
    "literate.api.fulltext",  # H8-3
    "literate.api.imports",  # H8-2
    "literate.api.dual",  # H8-4
    "literate.api.synthesis_plan",  # H8-6
    "literate.api.reporting",  # H8-13
)
"""Modules with a ``router(ctx)`` function; each H8 track adds its own line."""


class JobNotFoundError(LookupError):
    """No such job in this project (404)."""


class RecordNotFoundError(LookupError):
    """No such paper, upload or search run in this project (404)."""


class InputError(ValueError):
    """A request the API refuses as invalid input (422)."""


ERROR_STATUS: dict[type[Exception], int] = {
    ProjectNotFoundError: 404,
    JobNotFoundError: 404,
    RecordNotFoundError: 404,
    TransitionError: 409,
    ProjectExistsError: 409,
    BriefMissingError: 409,
    AttachmentError: 422,
    DecisionError: 422,
    GuideError: 422,
    AnswerError: 422,
    UploadError: 422,
    UnknownRecordError: 422,
    InvalidNameError: 422,
    UnknownBundleError: 422,
    ProtocolError: 422,
    QueryPlanError: 422,
    InputError: 422,
    AmendError: 422,
    UnstorableValueError: 422,  # e.g. a NUL in a message, which Postgres cannot store
    StoreError: 500,  # a corrupt project or a disk error: not the caller's input
}
"""The status each error answers with, as ``{"detail": str(error)}``, in both servers (SPEC
§3.10). Handlers are looked up along the error's class hierarchy, so ``ProjectNotFoundError`` (a
``StoreError``) is a 404, not a 500."""


class RuntimeFactory(Protocol):
    """Builds a runtime by name: :func:`~literate.runtime.select.make_runtime`, or a test's fake."""

    def __call__(self, name: str, tracker: CostTracker, **options: Any) -> AgentRuntime:
        """The runtime ``name``, recording to ``tracker``; ``options`` go to its constructor."""
        ...


RuntimeFor = Callable[[Store, str | None, str | None], tuple[CostTracker, AgentRuntime, str | None]]
"""``(store, runtime name, model) -> (tracker, runtime, model)``: see :func:`runtime_chooser`."""


def runtime_chooser(build_runtime: RuntimeFactory) -> RuntimeFor:
    """The ``runtime_for`` of an :class:`ApiContext`: the request's runtime and model, else the
    review's config, built with ``build_runtime``; a bad choice or a missing key is an
    :class:`InputError` (422)."""

    def runtime_for(
        store: Store, name: str | None, model: str | None
    ) -> tuple[CostTracker, AgentRuntime, str | None]:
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

    return runtime_for


def busy(slug: str) -> TransitionError:
    """The refusal of a write while a job of the project is queued or running (409)."""
    return TransitionError(f"a scoping run is in progress for {slug!r}; wait for it")


class JobManager(Protocol):
    """How a server runs the jobs its routes start (:func:`literate.api.projects.start_job`):
    :class:`Projects` in this process (the FastAPI app), or the Django server's Celery jobs, whose
    state is in Postgres so every web process agrees (H10-5)."""

    @property
    def after_job(self) -> Callable[[], None] | None:
        """The hook for a job runner a route builds itself (the upload's)."""
        ...

    def start(
        self,
        store: Store,
        name: str,
        kind: str,
        args: dict[str, Any],
        *,
        stage: str,
        runtime_for: RuntimeFor | None,
    ) -> str:
        """Queue the job kind ``kind`` with ``args``; the project is busy until it ends."""
        ...

    def status(self, slug: str, job_id: str) -> dict[str, Any]:
        """The job's state (``running``, ``done`` or ``failed``) and, once ended, its result and
        error (:class:`JobNotFoundError` for an unknown job)."""
        ...

    def refuse_if_busy(self, slug: str) -> None:
        """Raise :class:`TransitionError` (409) while a job of the project is queued or runs."""
        ...

    def close(self) -> None:
        """Let the jobs this manager started finish."""
        ...


class Projects:
    """Per-project job runners and the "a run is in progress" flag, in this process: the FastAPI
    app's job manager (one local user). Jobs are started by kind (:mod:`literate.api.jobs`) with
    JSON arguments, as a worker in another process would run them (H10-5)."""

    def __init__(self, after_job: Callable[[], None] | None = None) -> None:
        """``after_job`` runs on a runner's worker thread after each job (:class:`JobRunner`)."""
        self._after_job = after_job
        self._lock = threading.Lock()
        self._runners: dict[str, JobRunner] = {}
        self._busy: set[str] = set()

    @property
    def after_job(self) -> Callable[[], None] | None:
        """The hook every runner of this server gets, also one a route builds itself (the
        upload's)."""
        return self._after_job

    def start(
        self,
        store: Store,
        name: str,
        kind: str,
        args: dict[str, Any],
        *,
        stage: str,
        runtime_for: RuntimeFor | None,
    ) -> str:
        """Mark the project busy and queue the job kind ``kind`` with ``args`` on its runner, its
        events named ``name`` under ``stage``; the job id. Call under the project's write lock.

        The project is released only once the job's outcome is stored and its ``job.done`` or
        ``job.failed`` is written, so no write lands between the run and its record.

        Raises:
            KeyError: no job kind is registered under ``kind`` (nothing is queued).
            TypeError: ``args`` cannot be written as JSON (nothing is queued).
        """
        if kind not in job_kinds():
            raise KeyError(f"no job kind {kind!r}")
        args = job_args(args)  # what a worker in another process would receive
        env = JobEnv(store, runtime_for)
        slug = store.slug
        self.claim(slug)
        try:
            return self.runner(store).submit(
                name,
                lambda: run_job(kind, env, args),
                on_finish=lambda _: self.release(slug),
                stage=stage,
            )
        except BaseException:
            self.release(slug)
            raise

    def status(self, slug: str, job_id: str) -> dict[str, Any]:
        """``{"job_id", "state"}`` (``running``, ``done`` or ``failed``) and, once finished,
        ``result`` and ``error``.

        Raises:
            JobNotFoundError: no job ``job_id`` was started for the project.
        """
        runner = self.find(slug)
        try:
            if runner is None:
                raise KeyError(job_id)
            outcome = runner.outcome(job_id)
        except KeyError:
            raise JobNotFoundError(f"no job {job_id!r} in project {slug!r}") from None
        if outcome is None or self.is_busy(slug):
            # "done" only once the project accepts writes again, so a UI that waits for it can
            # act at once; the outcome is stored a moment before job.done and the release
            return {"job_id": job_id, "state": "running"}
        return {
            "job_id": job_id,
            "state": "done" if outcome.ok else "failed",
            "result": outcome.result,
            "error": outcome.error,
        }

    def runner(self, store: Store) -> JobRunner:
        """The project's job runner, made on first use."""
        with self._lock:
            if store.slug not in self._runners:
                # each job names its stage
                self._runners[store.slug] = JobRunner(store, after_job=self._after_job)
            return self._runners[store.slug]

    def find(self, slug: str) -> JobRunner | None:
        """The project's job runner, if a job was ever submitted to it."""
        with self._lock:
            return self._runners.get(slug)

    def refuse_if_busy(self, slug: str) -> None:
        """Raise if a run is in progress for the project."""
        with self._lock:
            if slug in self._busy:
                raise busy(slug)

    def claim(self, slug: str) -> None:
        """Mark the project busy until :meth:`release` (call under the project's write lock)."""
        with self._lock:
            self._busy.add(slug)

    def is_busy(self, slug: str) -> bool:
        """Whether a run is still in progress (its job.done may not be written yet)."""
        with self._lock:
            return slug in self._busy

    def release(self, slug: str) -> None:
        """The run is over: writes are allowed again."""
        with self._lock:
            self._busy.discard(slug)

    def close(self) -> None:
        """Let every queued job finish, then stop the runners."""
        with self._lock:
            runners = list(self._runners.values())
        for runner in runners:
            runner.close()


def thread_locks(
    projects: Projects,
) -> tuple[
    Callable[[str], AbstractContextManager[None]], Callable[[str], AbstractContextManager[None]]
]:
    """``(locked, writing)`` on in-process locks, one per project: the FastAPI app's, which runs
    in one process. The Django server takes a Postgres advisory lock instead."""
    locks: dict[str, threading.Lock] = {}
    guard = threading.Lock()

    @contextmanager
    def locked(slug: str) -> Iterator[None]:
        with guard:
            lock = locks.setdefault(slug, threading.Lock())
        with lock:
            yield

    @contextmanager
    def writing(slug: str) -> Iterator[None]:
        validate_slug(slug)  # no lock is created for a name that cannot be a project
        with locked(slug):
            projects.refuse_if_busy(slug)  # a running job writes on its own thread
            yield

    return locked, writing


@dataclass(frozen=True)
class ApiContext:
    """A server's shared helpers, as :func:`literate.api.app.create_app` (or the Django server's
    ``create_api``) built them."""

    root: Path
    """The projects folder (the folder store) or the file volume (the Postgres store)."""
    locked: Callable[[str], AbstractContextManager[None]]
    """Hold a project's lock for a read that may repair ``project.yaml``."""
    writing: Callable[[str], AbstractContextManager[None]]
    """Hold a project's lock for a write; refuses while a job runs on the project, and refuses a
    slug that cannot be a project (422) before any lock is taken."""
    runtime_for: RuntimeFor
    """``(tracker, runtime, model)`` for an agent run: the request's choice, else the config's."""
    projects: JobManager
    """The server's job manager, for agent runs in the background."""
    store_type: type[Store] = field(default=ProjectStore)
    """The store the server keeps projects in."""

    def store(self, slug: str) -> Store:
        """Open the project ``slug`` (404 through the server's handler when it does not exist)."""
        return self.store_type.open(self.root, slug)

    def flow(self, slug: str) -> ProjectFlow:
        """The project's flow (build it inside ``writing``)."""
        return ProjectFlow(self.store(slug))
