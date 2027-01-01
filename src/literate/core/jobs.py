"""Background jobs with an audit trail (SPEC §3.7 "Ingestion runs as a background job").

:class:`JobRunner` runs submitted callables in order on one worker thread and records each job in
``events.jsonl``: ``job.queued``, ``job.started``, then ``job.done`` or ``job.failed`` with the
error. The runner's lock is held while a job runs and while any ``job.*`` event is written, so a
job's own store writes never interleave with a ``job.queued`` written from the caller's thread;
writes made outside the runner while jobs run are the caller's to avoid (the CLI waits). That is
all a single local user needs (SPEC §4). The CLI submits and waits; the API submits and returns.

Job ids (``job-0001``, …) continue from the highest ``job.queued`` id in the project's
``events.jsonl``, read at each submit under a lock shared by every runner on that project in the
process, so a new runner (a CLI command, an API restart, an upload beside the API's runner) never
reuses an id. Each job's events carry the stage it was submitted for, or the runner's default.

**Jobs by name (H10-5).** A job a server starts is a *kind* registered here by name
(:func:`job_kind`), run as ``run_job(kind, env, args)`` with JSON arguments, so the same job runs
in the caller's process (the CLI, the tests) or in a worker process that only has the name
and the arguments. :class:`JobEnv` is what a kind gets besides its arguments: the project's store
and how to build a runtime. The kinds the API starts are in :mod:`literate.api.jobs`; importing it
registers them all. Nothing here imports a task queue (SPEC §2 rule 8).
"""

from __future__ import annotations

import contextlib
import json
import queue
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.models import Event
from literate.core.store_api import Store
from literate.core.tasks import task_of_job

JOB_QUEUED = "job.queued"
JOB_STARTED = "job.started"
JOB_DONE = "job.done"
JOB_FAILED = "job.failed"
JOB_ACTOR = "literate-jobs"
_JOB_ID = re.compile(r"^job-(\d+)$")
_SUBMIT_LOCKS: dict[str, threading.Lock] = {}
_SUBMIT_LOCKS_GUARD = threading.Lock()


RuntimeChooser = Callable[..., tuple[Any, Any, str | None]]
"""``(store, runtime name, model[, connection]) -> (tracker, runtime, model)``: the API's
``runtime_for``; ``connection`` (a model connection's id, H13-6b) is passed only when named."""


@dataclass(frozen=True)
class JobEnv:
    """What a job kind gets besides its arguments."""

    store: Store
    """The project the job works on."""
    runtime_for: RuntimeChooser | None = None
    """Builds the runtime an agent job runs on from the person's choice (``None`` for a server
    that starts no agent jobs)."""
    kind: str | None = None
    """The job kind being run (set by :func:`run_job`): its task picks the model connection
    (#1057)."""
    shared: Any = None
    """Something the jobs of one batch share in this process (the uploads' index of the library,
    #397); ``None`` when the job stands alone."""

    def runtime(self, args: dict[str, Any]) -> tuple[Any, Any, str | None]:
        """``(tracker, runtime, model)`` for the ``runtime`` and ``model`` named in ``args``, or
        the model ``connection`` it names (H13-6b)."""
        if self.runtime_for is None:
            raise RuntimeError("this job needs a runtime and none can be built here")
        if args.get("connection") is not None:
            return self.runtime_for(
                self.store, args.get("runtime"), args.get("model"), args["connection"]
            )
        task = task_of_job(self.kind, args) if self.kind else None
        if task is None:
            return self.runtime_for(self.store, args.get("runtime"), args.get("model"))
        return self.runtime_for(self.store, args.get("runtime"), args.get("model"), task=task)


JobFunction = Callable[[JobEnv, dict[str, Any]], Any]
"""A job kind: runs with its environment and its JSON arguments; returns the job's result.

In this process the result is passed back as it is (a pydantic model or a dict). A worker in
another process has to store it, so the Celery part (#511) writes results as JSON there."""
_KINDS: dict[str, JobFunction] = {}


def job_kind(name: str) -> Callable[[JobFunction], JobFunction]:
    """Register the decorated function as the job kind ``name``.

    Raises:
        ValueError: another function is already registered under ``name``.
    """

    def register(fn: JobFunction) -> JobFunction:
        if _KINDS.get(name, fn) is not fn:
            raise ValueError(f"job kind {name!r} is already registered")
        _KINDS[name] = fn
        return fn

    return register


def job_kinds() -> tuple[str, ...]:
    """The names of the job kinds registered so far, sorted."""
    return tuple(sorted(_KINDS))


def job_args(args: dict[str, Any]) -> dict[str, Any]:
    """``args`` as they arrive after a trip through JSON (what a worker process receives).

    Raises:
        TypeError: a value cannot be written as JSON (a bug in the caller, not bad input).
    """
    return dict(json.loads(json.dumps(args)))


def run_job(kind: str, env: JobEnv, args: dict[str, Any]) -> Any:
    """Run the job kind ``kind`` with ``args``; its result, or the error it raises.

    Raises:
        KeyError: no job kind is registered under ``kind``.
    """
    try:
        fn = _KINDS[kind]
    except KeyError:
        raise KeyError(f"no job kind {kind!r}") from None
    return fn(replace(env, kind=kind), args)


def submit_lock(store: Store) -> threading.Lock:
    """The lock every runner on one project holds while it picks an id and writes job.queued."""
    with _SUBMIT_LOCKS_GUARD:
        return _SUBMIT_LOCKS.setdefault(store.location, threading.Lock())


def job_event(kind: str, job_id: str, name: str, stage: str | None, **extra: object) -> Event:
    """The ``job.*`` event every job manager writes (``error`` on ``job.failed``), so a job's
    events are the same whichever job manager ran it."""
    return Event(
        kind=kind, stage=stage, by=JOB_ACTOR, data={"job_id": job_id, "name": name, **extra}
    )


def next_job_number(store: Store) -> int:
    """One more than the highest ``job-NNNN`` id queued in the project so far (1 for none)."""
    numbers = [
        int(match.group(1))
        for event in store.read("events")
        if event.kind == JOB_QUEUED and (match := _JOB_ID.match(str(event.data.get("job_id", ""))))
    ]
    return max(numbers, default=0) + 1


class JobOutcome(BaseModel):
    """How one job ended: its return value, or the error it raised."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    id: str
    name: str
    ok: bool
    result: Any = None
    error: str | None = None
    exception: BaseException | None = None
    """The exception itself, for callers that branch on its type."""


_Item = tuple[str, str, Callable[[], Any], Callable[[JobOutcome], None] | None]


class JobRunner:
    """One worker thread running jobs in submission order, each recorded as events."""

    def __init__(
        self,
        store: Store,
        stage: str | None = None,
        *,
        after_job: Callable[[], None] | None = None,
    ) -> None:
        """
        Args:
            store: Where the job events go.
            stage: The default ``stage`` on those events (the checkpoint the jobs serve); a job
                submitted with its own ``stage`` uses that instead.
            after_job: Called on the worker thread after each job and its ``on_finish`` (an
                exception it raises is ignored): the Django server closes the thread's database
                connection there.
        """
        self._store = store
        self._after_job = after_job
        self._stage = stage
        self._stages: dict[str, str | None] = {}
        self._queue: queue.Queue[_Item | None] = queue.Queue()
        self._lock = threading.RLock()
        self._outcomes: dict[str, JobOutcome] = {}
        self._order: list[str] = []
        self._next = 1
        self._thread: threading.Thread | None = None
        self._closed = False

    def submit(
        self,
        name: str,
        fn: Callable[[], Any],
        *,
        on_finish: Callable[[JobOutcome], None] | None = None,
        stage: str | None = None,
    ) -> str:
        """Queue ``fn`` to run after the jobs before it; returns the job id.

        ``stage`` goes on this job's events (the runner's default when ``None``).

        ``on_finish`` is called on the worker thread with the job's outcome once it is stored and
        its ``job.done``/``job.failed`` event is written (an exception it raises is ignored).

        Raises:
            RuntimeError: the runner was closed.
        """
        if self._closed:
            raise RuntimeError("the job runner is closed")
        # the runner's lock orders this with its own job events; the project's submit lock keeps
        # two runners on one project from reading the same next id
        with self._lock, submit_lock(self._store):
            number = max(self._next, next_job_number(self._store))
            self._next = number + 1
            job_id = f"job-{number:04d}"
            self._stages[job_id] = stage if stage is not None else self._stage
            self._record(JOB_QUEUED, job_id, name)
        self._order.append(job_id)
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="literate-jobs", daemon=True)
            self._thread.start()
        self._queue.put((job_id, name, fn, on_finish))
        return job_id

    def wait(self) -> list[JobOutcome]:
        """Block until every submitted job has finished; outcomes in submission order."""
        self._queue.join()
        return [self._outcomes[job_id] for job_id in self._order]

    def outcome(self, job_id: str) -> JobOutcome | None:
        """How the job ended, or ``None`` while it is queued or running.

        Raises:
            KeyError: no job with that id was submitted to this runner.
        """
        if job_id not in self._order:
            raise KeyError(job_id)
        return self._outcomes.get(job_id)

    def close(self) -> None:
        """Finish the queued jobs and stop the worker; nothing can be submitted afterwards."""
        self._closed = True
        if self._thread is not None:
            self._queue.put(None)
            self._thread.join()

    def __enter__(self) -> JobRunner:
        """The runner itself; leaving the block closes it after the queued jobs finish."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Close the runner (see :meth:`close`)."""
        self.close()

    def _work(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                return
            job_id, name, fn, on_finish = item
            try:
                with self._lock:  # the job's own store writes are serialised with job.* events
                    self._run(job_id, name, fn)
            except BaseException as exc:  # the event log failed, or SystemExit: recorded, and the
                # worker carries on, because a dead worker would leave wait() blocked for ever
                error = f"{type(exc).__name__}: {exc}"
                # if only the job.started write failed, job.failed below can stand without it
                if job_id not in self._outcomes:  # the job itself raised past _run's handler
                    self._outcomes[job_id] = JobOutcome(
                        id=job_id, name=name, ok=False, error=error, exception=exc
                    )
                    # the log write may be what failed; the in-memory outcome stands either way
                    with contextlib.suppress(Exception):
                        self._record(JOB_FAILED, job_id, name, error=error)
            finally:
                if on_finish is not None:
                    with contextlib.suppress(Exception):  # a callback must not stop the worker
                        on_finish(self._outcomes[job_id])
                if self._after_job is not None:
                    with contextlib.suppress(Exception):
                        self._after_job()
                self._queue.task_done()

    def _run(self, job_id: str, name: str, fn: Callable[[], Any]) -> None:
        self._record(JOB_STARTED, job_id, name)
        try:
            result = fn()
        except Exception as exc:  # a failed job is recorded and the next one runs
            error = f"{type(exc).__name__}: {exc}"
            self._outcomes[job_id] = JobOutcome(
                id=job_id, name=name, ok=False, error=error, exception=exc
            )
            self._record(JOB_FAILED, job_id, name, error=error)
        else:
            self._outcomes[job_id] = JobOutcome(id=job_id, name=name, ok=True, result=result)
            self._record(JOB_DONE, job_id, name)

    def _record(self, kind: str, job_id: str, name: str, **extra: object) -> None:
        with self._lock:
            stage = self._stages.get(job_id, self._stage)
            self._store.append("events", job_event(kind, job_id, name, stage, **extra))
