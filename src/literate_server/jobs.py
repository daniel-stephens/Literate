"""The Django server's jobs, run by the Celery worker, their state in Postgres (SPEC §3.10, H10-5).

A route starts a job (:class:`CeleryJobs.start`, under the project's advisory write lock): the
``job.queued`` event and a ``jobs`` row in state ``queued`` are written, and a message naming the
row is sent to the worker. The worker's task (:func:`run`) takes the row (``running``), writes
``job.started``, runs the job kind of :mod:`literate.api.jobs` with the row's JSON arguments, then
writes ``job.done`` or ``job.failed`` and ends the row (``done`` or ``failed``, with the result or
the error). The events and their numbering are the FastAPI app's (:func:`~literate.core.jobs.
job_event`); the row is what every web process reads: a project with a queued or running job
refuses writes (409), and ``GET …/jobs/{id}`` answers from it.

**Cut-off jobs.** When the worker starts (:func:`recover`, on Celery's ``worker_ready``), a job
that is still ``running`` was cut off by the worker stopping: it is recorded ``job.failed`` with
:data:`~literate.api.jobs.CUT_OFF` as its error, the checkpoint it was drafting fails with that
reason, and its row ends ``failed``, so the person can start it again. A job still ``queued`` is
sent again, in case its message was lost with the worker (a message for a job that is no longer
queued is ignored, so a job never runs twice). This assumes one worker service, as the compose
files run (SPEC §4: one server).
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from celery.signals import worker_ready
from django.db import connections, transaction
from django.utils import timezone
from pydantic_core import to_jsonable_python

from literate.api.context import JobNotFoundError, RuntimeFactory, busy, runtime_chooser
from literate.api.jobs import CUT_OFF, record_cut_off
from literate.core.jobs import (
    JOB_DONE,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_STARTED,
    JobEnv,
    job_args,
    job_event,
    job_kinds,
    next_job_number,
    run_job,
    submit_lock,
)
from literate.core.store_api import Store
from literate.runtime.select import make_runtime
from literate_server.celery import app
from literate_server.store import models as m
from literate_server.store.postgres import PostgresStore

log = logging.getLogger(__name__)

QUEUED, RUNNING, DONE, FAILED = "queued", "running", "done", "failed"
ACTIVE = (QUEUED, RUNNING)
"""A project with a job in one of these states refuses writes."""
_factory: RuntimeFactory = make_runtime


def use_runtime_factory(factory: RuntimeFactory | None) -> None:
    """Build the worker's runtimes with ``factory`` (default :func:`make_runtime`): tests run the
    worker in their own process and pass the fake runtime's factory."""
    global _factory
    _factory = factory or make_runtime


class CeleryJobs:
    """The Django server's :class:`~literate.api.context.JobManager`: jobs run by the Celery
    worker, their state in the ``jobs`` table."""

    def __init__(self, files_dir: Path) -> None:
        """``files_dir`` is the file volume of the server's stores, which the worker opens too."""
        self._files_dir = files_dir
        self._started = False
        self._after_job: Callable[[], None] = connections.close_all

    @property
    def after_job(self) -> Callable[[], None]:
        """Close the thread's database connections after a job a route runs itself (the upload's
        ingest, which the request waits for)."""
        return self._after_job

    def start(
        self,
        store: Store,
        name: str,
        kind: str,
        args: dict[str, Any],
        *,
        stage: str,
        runtime_for: Any = None,
    ) -> str:
        """Write ``job.queued`` and a ``queued`` row, then send the row to the worker; the job id.
        Call under the project's write lock, which is what keeps two web processes from taking
        one id. ``runtime_for`` is not used: the worker builds the runtime from ``args``.

        Raises:
            KeyError: no job kind is registered under ``kind`` (nothing is written).
            TypeError: ``args`` cannot be written as JSON (nothing is written).
            Exception: the message could not be sent; the job is recorded ``failed`` first.
        """
        if kind not in job_kinds():
            raise KeyError(f"no job kind {kind!r}")
        args = job_args(args)
        self._started = True
        with submit_lock(store):
            job_id = f"job-{next_job_number(store):04d}"
            store.append("events", job_event(JOB_QUEUED, job_id, name, stage))
        try:
            row = m.JobRow.objects.create(
                project=m.Project.objects.get(slug=store.slug),
                job_id=job_id,
                kind=kind,
                name=name,
                stage=stage,
                args=args,
                files_dir=str(self._files_dir),
                state=QUEUED,
            )
        except Exception as exc:  # the queued job must not be left without an end
            error = f"the job could not be queued: {type(exc).__name__}: {exc}"
            store.append("events", job_event(JOB_FAILED, job_id, name, stage, error=error))
            raise
        try:
            run.delay(row.pk)
        except Exception as exc:  # no broker: the job never runs, and the project is freed
            _end(store, row, FAILED, error=f"the job could not be queued: {exc}")
            raise
        return job_id

    def status(self, slug: str, job_id: str) -> dict[str, Any]:
        """The job's state from its row; ``running`` until the row ends, which is after the
        job's ``job.done``/``job.failed`` is written.

        Raises:
            JobNotFoundError: no such job in the project.
        """
        row = m.JobRow.objects.filter(project__slug=slug, job_id=job_id).first()
        if row is None:
            raise JobNotFoundError(f"no job {job_id!r} in project {slug!r}")
        if row.state in ACTIVE:
            return {"job_id": job_id, "state": "running"}
        return {"job_id": job_id, "state": row.state, "result": row.result, "error": row.error}

    def refuse_if_busy(self, slug: str) -> None:
        """Raise (409) while a job of the project is queued or running, in any process."""
        if m.JobRow.objects.filter(project__slug=slug, state__in=ACTIVE).exists():
            raise busy(slug)

    def close(self, timeout: float = 60.0) -> None:
        """Wait until the jobs on this server's file volume have ended (tests, before they empty
        the tables); the worker runs them, so nothing is stopped here."""
        if not self._started:
            return
        deadline = time.monotonic() + timeout
        active = m.JobRow.objects.filter(files_dir=str(self._files_dir), state__in=ACTIVE)
        while active.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        connections.close_all()


def _end(
    store: Store, row: m.JobRow, state: str, *, error: str | None = None, result: Any = None
) -> None:
    """Write the job's ``job.done``/``job.failed`` event, then end its row (in that order, so a
    job reads ``running`` until its end is in the log). The row ends even if the event cannot be
    written, so the project is never left busy."""
    kind = JOB_DONE if state == DONE else JOB_FAILED
    extra = {} if error is None else {"error": error}
    try:
        store.append("events", job_event(kind, row.job_id, row.name, row.stage, **extra))
    finally:
        row.state, row.error, row.result, row.ended = state, error, result, timezone.now()
        row.save(update_fields=["state", "error", "result", "ended"])


@app.task(name="literate.run_job")  # type: ignore[misc]  # Celery is untyped
def run(pk: int) -> None:
    """Run the queued job ``pk`` (the worker's one task); a job that is no longer queued (a second
    message for it, or one already failed) is left alone."""
    try:
        execute(pk)
    finally:
        connections.close_all()


def execute(pk: int, worker: str = "") -> None:
    """Take the job ``pk`` if it is queued, run its kind, and record how it ended.

    An exception the job raises is its failure (``job.failed`` with the error). Anything that
    stops the process mid-job (the worker killed, ``SystemExit``) leaves the row ``running``,
    which :func:`recover` fails when the worker starts again.
    """
    with transaction.atomic():
        row = (
            m.JobRow.objects.select_for_update()
            .select_related("project")
            .filter(pk=pk, state=QUEUED)
            .first()
        )
        if row is None:
            return
        row.state, row.started, row.worker = RUNNING, timezone.now(), worker or None
        row.save(update_fields=["state", "started", "worker"])
    store = PostgresStore.open(Path(row.files_dir), row.project.slug)
    try:
        store.append("events", job_event(JOB_STARTED, row.job_id, row.name, row.stage))
        env = JobEnv(store, runtime_chooser(_factory))
        result = run_job(row.kind, env, row.args)
    except Exception as exc:  # the job failed: recorded, and the project accepts writes again
        log.info("job %s of %s failed: %s", row.job_id, row.project.slug, exc)
        _end(store, row, FAILED, error=f"{type(exc).__name__}: {exc}")
    else:
        _end(store, row, DONE, result=to_jsonable_python(result))


def recover(reason: str = CUT_OFF) -> list[str]:
    """Fail every job cut off by a stopped worker and send the queued ones again; the cut-off
    jobs as ``<slug>/<job id>``. Run when the worker starts."""
    cut: list[str] = []
    for row in m.JobRow.objects.filter(state=RUNNING).select_related("project").order_by("pk"):
        store = PostgresStore.open(Path(row.files_dir), row.project.slug)
        try:
            record_cut_off(store, row.kind, row.job_id, row.name, row.stage, reason)
        finally:
            row.state, row.error, row.ended = FAILED, reason, timezone.now()
            row.save(update_fields=["state", "error", "ended"])
        cut.append(f"{row.project.slug}/{row.job_id}")
        log.warning("job %s of %s was cut off: recorded as failed", row.job_id, row.project.slug)
    for pk in m.JobRow.objects.filter(state=QUEUED).order_by("pk").values_list("pk", flat=True):
        run.delay(pk)
    return cut


@worker_ready.connect  # type: ignore[misc]
def _on_worker_ready(**_: Any) -> None:
    """The worker has started: no job can be running in it yet."""
    try:
        recover()
    finally:
        with contextlib.suppress(Exception):
            connections.close_all()  # not shared with the pool's processes
