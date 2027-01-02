"""What an API route gets from its server (SPEC §3.10).

The Django server builds an :class:`ApiContext` over the Postgres store and passes it to the route
functions of ``literate.api``. Nothing here imports a web framework: the errors a route raises are
plain exceptions, and :data:`ERROR_STATUS` says which status each one answers with.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from pydantic import BaseModel

from literate.core.amend import AmendError
from literate.core.answers import AnswerError
from literate.core.attachments import AttachmentError
from literate.core.brief import BriefMissingError
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.guide import GuideError
from literate.core.machine import TransitionError
from literate.core.nul import contains_nul
from literate.core.paths import InvalidNameError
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
from literate.core.tasks import Task
from literate.ingest.upload import UploadError
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.connection import ConnectionFor
from literate.runtime.cost import CostTracker
from literate.runtime.select import runtime_name_from_env, server_models_enabled


class JobNotFoundError(LookupError):
    """No such job in this project (404)."""


class RecordNotFoundError(LookupError):
    """No such paper, upload or search run in this project (404)."""


class InputError(ValueError):
    """A request the API refuses as invalid input (422)."""


OWN_MODEL = (
    "This server runs only on your own model: add your own model under Model connections and"
    " choose it for this review."
)
"""Why a run without a model connection is refused when the server runs no model of its own."""


class OwnModelNeededError(Exception):
    """A run, or a check of the server's own models, on a server that runs no model of its own
    (``LITERATE_SERVER_MODELS=off``, #990): 409, saying to add a connection."""

    def __init__(self, message: str = OWN_MODEL) -> None:
        super().__init__(message)


def require_server_models() -> None:
    """Refuse when the server runs no model of its own (``LITERATE_SERVER_MODELS=off``).

    Raises:
        OwnModelNeededError: it is off.
        InputError: the setting is neither on nor off.
    """
    try:
        enabled = server_models_enabled()
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    if not enabled:
        raise OwnModelNeededError


ERROR_STATUS: dict[type[Exception], int] = {
    OwnModelNeededError: 409,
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
"""The status each error answers with, as ``{"detail": str(error)}`` (SPEC
§3.10). Handlers are looked up along the error's class hierarchy, so ``ProjectNotFoundError`` (a
``StoreError``) is a 404, not a 500."""


NUL_REFUSED = "{what} contains a NUL character, which cannot be stored"
"""The 422 of a body holding a NUL character, which the database store cannot keep
(``decisions/490.md``)."""
FILE_CHUNK_BYTES = 64 * 1024
"""How much of a file one read of a download takes."""


def refuse_nul(value: object, what: str = "the request") -> None:
    """422 for a NUL anywhere in ``value`` (a request body, a list of rows, a text), before a lock
    is taken, anything is written or a paid call is made. The one NUL check of the routes (#507)."""
    if contains_nul(value.model_dump() if isinstance(value, BaseModel) else value):
        raise InputError(NUL_REFUSED.format(what=what))


def file_chunks(handle: BinaryIO, size: int = FILE_CHUNK_BYTES) -> Generator[bytes]:
    """The handle's bytes in chunks of ``size``; it is closed when they run out (or the iterator
    is closed, as at a disconnect)."""
    try:
        while chunk := handle.read(size):
            yield chunk
    finally:
        handle.close()


class RuntimeFactory(Protocol):
    """Builds a runtime by name: :func:`~literate.runtime.select.make_runtime`, or a test's fake."""

    def __call__(self, name: str, tracker: CostTracker, **options: Any) -> AgentRuntime:
        """The runtime ``name``, recording to ``tracker``; ``options`` go to its constructor."""
        ...


class RuntimeFor(Protocol):
    """``(store, runtime name, model[, connection]) -> (tracker, runtime, model)``: see
    :func:`runtime_chooser`."""

    def __call__(
        self,
        store: Store,
        name: str | None,
        model: str | None,
        connection: int | None = None,
        *,
        task: Task | None = None,
    ) -> tuple[CostTracker, AgentRuntime, str | None]: ...


def runtime_chooser(
    build_runtime: RuntimeFactory,
    connection_for: ConnectionFor | None = None,
    check_address: Callable[[str], None] | None = None,
) -> RuntimeFor:
    """The ``runtime_for`` of an :class:`ApiContext`: the request's runtime and model, else the
    review's config, built with ``build_runtime``; a bad choice or a missing key is an
    :class:`InputError` (422).

    A config naming a model connection (H13-6a) runs on it when the request names no runtime or
    model: ``connection_for`` (the server's) looks it up with its key, and the tracker prices its
    model with the connection's prices. Without ``connection_for`` (the CLI) such a config is
    refused. A ``connection`` named in the call (a model check, H13-6b) is used the same way,
    whatever the config names; the route has checked that it is the caller's own. ``task``
    (#1057) picks that task's own connection (``ReviewConfig.tasks``) before the review's.

    ``check_address`` (the server's) refuses a ``local`` address in the config that may not be
    called from the server (H13-6a2, ``decisions/608.md``); it raises ``ValueError``.

    With ``LITERATE_SERVER_MODELS=off`` (#990) only a connection can run: a review without one,
    or a request naming a runtime or model of the server's, raises :class:`OwnModelNeededError`
    (409). A connection never falls back to a server key (:meth:`ModelConnection.options`)."""

    def runtime_for(
        store: Store,
        name: str | None,
        model: str | None,
        connection: int | None = None,
        *,
        task: Task | None = None,
    ) -> tuple[CostTracker, AgentRuntime, str | None]:
        try:
            config = load_config(store)
            if connection is None and not (name or model):
                # the task's own connection, else the review's (#1057)
                connection = config.tasks.get(task) if task else None
                connection = connection or config.connection
            name, model = resolve_agent(config, name, model)
        except ReviewConfigError as exc:
            raise InputError(str(exc)) from exc
        if connection is not None:
            if connection_for is None:
                raise InputError("a model connection can be used only on the server")
            try:
                found = connection_for(store, connection, True)
                budget = review_budget(config)
            except ValueError as exc:  # the connection is gone or cannot be used
                raise InputError(str(exc)) from exc
            tracker = CostTracker(store, budget_usd=budget, prices=found.prices())
            try:
                runtime = build_runtime(found.runtime, tracker, **found.options())
            except (ValueError, RuntimeConfigError) as exc:
                raise InputError(f"cannot start the connection {found.name!r}: {exc}") from exc
            return tracker, runtime, found.model
        # no connection: only the server's own runtimes are left, which may be turned off (#990)
        require_server_models()
        try:
            chosen = name or runtime_name_from_env()
            tracker = CostTracker(store, budget_usd=review_budget(config))
        except ValueError as exc:  # unknown runtime name, bad LITERATE_BUDGET_USD
            raise InputError(str(exc)) from exc
        try:
            options = runtime_options(config, chosen, model)
            if check_address is not None and options.get("base_url"):
                check_address(options["base_url"])
            return tracker, build_runtime(chosen, tracker, **options), model
        except (ValueError, RuntimeConfigError) as exc:  # no API key; bugs propagate as 500
            raise InputError(f"cannot start the {chosen} runtime: {exc}") from exc

    return runtime_for


def busy() -> TransitionError:
    """The refusal of a write while a job of the project is queued or running (409), in the words
    the page shows the person."""
    return TransitionError(
        "The agent's run is still in progress. Wait for it to finish, then try again."
    )


class JobManager(Protocol):
    """How a server runs the jobs its routes start (:func:`literate.api.projects.start_job`):
    the Django server's Celery jobs, whose state is in Postgres so every web process agrees
    (H10-5)."""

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

    def running(self, slug: str) -> dict[str, Any] | None:
        """The project's queued or running job (``job_id``, ``name``, ``stage``), for which writes
        are refused; ``None`` when there is none."""
        ...

    def refuse_if_busy(self, slug: str) -> None:
        """Raise :class:`TransitionError` (409) while a job of the project is queued or runs."""
        ...

    def close(self) -> None:
        """Let the jobs this manager started finish."""
        ...


@dataclass(frozen=True)
class ApiContext:
    """A server's shared helpers, as the Django server's ``create_api`` built them."""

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
    connection_for: ConnectionFor | None = None
    """The server's lookup of a person's model connection (H13-6a); ``None`` outside the server."""

    def store(self, slug: str) -> Store:
        """Open the project ``slug`` (404 through the server's handler when it does not exist)."""
        return self.store_type.open(self.root, slug)

    def flow(self, slug: str) -> ProjectFlow:
        """The project's flow (build it inside ``writing``)."""
        return ProjectFlow(self.store(slug))
