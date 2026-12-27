"""The Django server's jobs, run by the Celery worker, their state in Postgres (SPEC §3.10, H10-5).

A route starts a job (:class:`CeleryJobs.start`, under the project's advisory write lock): the
``job.queued`` event and a ``jobs`` row in state ``queued`` are written, and a message naming the
row is sent to the worker. The worker's task (:func:`run`) takes the row (``running``), writes
``job.started``, runs the job kind of :mod:`literate.api.jobs` with the row's JSON arguments, then
writes ``job.done`` or ``job.failed`` and ends the row (``done`` or ``failed``, with the result or
the error). The events and their numbering are those the FastAPI app wrote
(:func:`~literate.core.jobs.job_event`); the row is what every web process reads: a project with
a queued or running job refuses writes (409), and ``GET …/jobs/{id}`` answers from it.

**Cut-off jobs.** When the worker starts (:func:`recover`, on Celery's ``worker_ready``), a job
that is still ``running`` was cut off by the worker stopping; when the worker starts a pool
process (:func:`reap_lost`, on ``worker_process_init``), a job whose pool process (``worker``,
``<hostname>:<pid>:<thread>``) has died was cut off with it. Such a job is recorded
``job.failed`` with :data:`~literate.api.jobs.CUT_OFF` as its error, the checkpoint it was
drafting fails with that reason, and its row ends ``failed``, so the person can start it again.
A job still ``queued`` is sent again, in case its message was lost with the worker (a message for
a job that is no longer queued is ignored, so a job never runs twice). This assumes one worker
service, as the compose files run (SPEC §4: one server).
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from celery.signals import worker_process_init, worker_ready
from django.db import Error as DatabaseError
from django.db import connections, transaction
from django.utils import timezone
from pydantic_core import to_jsonable_python

from literate.api.context import JobNotFoundError, RuntimeFactory, busy, runtime_chooser
from literate.api.jobs import CUT_OFF, fail_drafting, record_cut_off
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
from literate.core.models import Event
from literate.core.store_api import Store
from literate.runtime.select import make_runtime
from literate_server.celery import app
from literate_server.connections.address import check_address
from literate_server.connections.lookup import connection_for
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
            _end(row, FAILED, error=f"the job could not be queued: {exc}")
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

    def running(self, slug: str) -> dict[str, Any] | None:
        """The project's oldest queued or running job, in any process; ``None`` when it is free."""
        row = m.JobRow.objects.filter(project__slug=slug, state__in=ACTIVE).order_by("pk").first()
        return None if row is None else {"job_id": row.job_id, "name": row.name, "stage": row.stage}

    def refuse_if_busy(self, slug: str) -> None:
        """Raise (409) while a job of the project is queued or running, in any process."""
        if self.running(slug) is not None:
            raise busy()

    def close(self, timeout: float = 60.0) -> None:
        """Wait until the jobs on this server's file volume have ended (tests, before they empty
        the tables); the worker runs them, so nothing is stopped here."""
        if not self._started:
            return
        deadline = time.monotonic() + timeout
        active = m.JobRow.objects.filter(files_dir=str(self._files_dir), state__in=ACTIVE)
        while active.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if active.exists():
            log.warning("jobs on %s still active after %.0f s", self._files_dir, timeout)
        connections.close_all()


RETRY_DELAYS: tuple[float, ...] = (0.5, 1, 2, 4, 8, 15)
"""Waits between the tries of a job's end writes (about 30 s in all, longer than a database
restart). Tests shorten it."""


def _retrying(what: str, write: Callable[[], None]) -> None:
    """Run ``write``; while it fails, again on new database connections after each wait of
    :data:`RETRY_DELAYS` (the connection may have dropped with the error the job ended on, and
    the database may be restarting). The last error is raised."""
    for delay in RETRY_DELAYS:
        try:
            write()
            return
        except Exception:
            log.exception("%s failed; trying again in %s s on a new connection", what, delay)
            with contextlib.suppress(Exception):
                connections.close_all()
            time.sleep(delay)
    write()


def _ending(store: Store, job_id: str) -> Event | None:
    """The ``job.done`` or ``job.failed`` already written for ``job_id``, if any."""
    for event in store.read("events"):
        if event.kind in (JOB_DONE, JOB_FAILED) and event.data.get("job_id") == job_id:
            return event
    return None


def _open(row: m.JobRow) -> PostgresStore:
    return PostgresStore.open(Path(row.files_dir), row.project.slug)


def _end(
    row: m.JobRow,
    state: str,
    *,
    error: str | None = None,
    result: Any = None,
    fail_checkpoint: bool = False,
) -> None:
    """Write the job's ``job.done``/``job.failed`` event, then end its row (in that order, so a
    job reads ``running`` until its end is in the log). Each write is tried again
    (:func:`_retrying`), the event is not written twice, and the row ends even if the event
    cannot be written, so the project is never left busy. With ``fail_checkpoint`` (the job lost
    its database, so its stage could not record its own failure) a checkpoint the job was
    drafting fails with the error too."""
    kind = JOB_DONE if state == DONE else JOB_FAILED
    if error is not None:
        error = error.replace("\x00", "")  # the store refuses a NUL (decisions/478.md)
    extra = {} if error is None else {"error": error}

    was = row.state  # ``running``, or ``queued`` for a job that could not be sent to the worker

    def event() -> None:
        store = _open(row)
        if _ending(store, row.job_id) is None:
            store.append("events", job_event(kind, row.job_id, row.name, row.stage, **extra))

    def append() -> None:
        event()
        if fail_checkpoint and error is not None:
            fail_drafting(_open(row), row.kind, row.stage, error)

    def save() -> None:
        row.state, row.error, row.result, row.ended = state, error, result, timezone.now()
        row.save(update_fields=["state", "error", "result", "ended"])

    appended = saved = False
    try:
        try:
            _retrying(f"writing the end of {row.job_id}", append)
            appended = True
        finally:
            _retrying(f"ending the row of {row.job_id}", save)
            saved = True
    except Exception:
        # the database stayed away past every retry: this process still knows how the job ended,
        # so it keeps trying what is left of the two writes
        if not saved:
            _end_later(row, was, append if not appended else None, save)
        elif not appended:  # the row ended, so the project is free and may be at work again:
            _end_later(row, was, event, None)  # only the event, never a checkpoint's failure
        raise


LATE_RETRY_SECONDS = 60.0
"""How long :func:`_end_later` waits between its tries."""
LATE_RETRIES = 120
"""How many times it tries (two hours): past that the row is left to :func:`recover`."""


def _end_later(
    row: m.JobRow,
    was: str,
    append: Callable[[], None] | None,
    save: Callable[[], None] | None,
) -> threading.Thread | None:
    """Keep trying to write what :func:`_end` could not (#513): a daemon thread that, every
    :data:`LATE_RETRY_SECONDS`, writes what is still owed once the database is back, and stops
    at the first success or after :data:`LATE_RETRIES` tries.

    When the row is owed (``save``), the project is still busy, so no other run can have
    started: the row is claimed (``FOR UPDATE SKIP LOCKED``) and checked to be in the state it
    had (``was``) in one transaction with both writes, as :func:`_cut_off` claims it, so the
    thread and a recovery never both end it; if the row was ended elsewhere the thread stops and
    says so. When only the event is owed, the row has ended and the project may be at work
    again, so ``append`` must write the event alone.

    Without it a job that outlived a long outage left its project busy until its pool process
    took another job, which never comes if that project is the only one at work; and a job whose
    row ended without its event kept a log with no end for it."""
    if LATE_RETRIES < 1 or (append is None and save is None):
        return None

    def write() -> bool:
        """One try; whether there is nothing left to do."""
        if save is None:
            assert append is not None
            append()
            log.warning("the end event of %s was written late", row.job_id)
            return True
        with transaction.atomic():
            claimed = m.JobRow.objects.select_for_update(skip_locked=True).filter(
                pk=row.pk, state=was
            )
            if not claimed.exists():
                if m.JobRow.objects.filter(pk=row.pk, state=was).exists():
                    return False  # another process holds it now: look again next time
                log.warning("the end of %s was written elsewhere: nothing owed", row.job_id)
                return True
            if append is not None:
                append()
            save()
        log.warning("the end of %s was written late", row.job_id)
        return True

    def work() -> None:
        try:
            for _ in range(LATE_RETRIES):
                time.sleep(LATE_RETRY_SECONDS)
                try:
                    if write():
                        return
                except Exception:
                    log.exception("the end of %s still cannot be written", row.job_id)
                    with contextlib.suppress(Exception):
                        connections.close_all()
            log.error("the end of %s was never written: left to recovery", row.job_id)
        finally:
            with contextlib.suppress(Exception):
                connections.close_all()

    thread = threading.Thread(target=work, name=f"end-{row.job_id}", daemon=True)
    thread.start()
    return thread


@app.task(name="literate.run_job")  # type: ignore[untyped-decorator]  # Celery is untyped
def run(pk: int) -> None:
    """Run the queued job ``pk`` (the worker's one task); a job that is no longer queued (a second
    message for it, or one already failed) is left alone."""
    try:
        execute(pk, worker=_this_worker())
    finally:
        connections.close_all()


def _this_worker() -> str:
    """``<hostname>:<pid>:<thread>``: what runs one job at a time (a prefork pool process, or one
    thread of a threads pool)."""
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def execute(pk: int, worker: str = "") -> None:
    """Take the job ``pk`` if it is queued, run its kind, and record how it ended.

    ``worker`` (:func:`_this_worker`) is what runs it, kept on the row so a job whose process died
    can be found (:func:`reap_lost`); another ``running`` row of the same ``worker`` is a job
    whose end could not be written, and is failed now (it runs one job at a time). An exception
    raised by the job, or while opening its project or converting its result, is its failure
    (``job.failed`` with the error; a database error fails the checkpoint it was drafting too).
    Anything that stops the process mid-job (the worker killed, ``SystemExit``) leaves the row
    ``running``, which :func:`reap_lost` or :func:`recover` fails.
    """
    taken: list[m.JobRow] = []

    def take() -> None:
        with transaction.atomic():
            row = (
                m.JobRow.objects.select_for_update()
                .select_related("project")
                .filter(pk=pk, state=QUEUED)
                .first()
            )
            if row is not None:
                row.state, row.started, row.worker = RUNNING, timezone.now(), worker or None
                row.save(update_fields=["state", "started", "worker"])
                taken.append(row)

    _retrying(f"taking job row {pk}", take)  # the message is already acknowledged
    if not taken:
        return
    row = taken[0]
    if worker:
        try:
            stale = m.JobRow.objects.filter(state=RUNNING, worker=worker).exclude(pk=row.pk)
            _cut_off_each(list(stale.select_related("project").order_by("pk")), CUT_OFF)
        except Exception:  # never in the way of the job just taken
            log.exception("could not look for stale jobs of %s", worker)
    try:
        store = _open(row)
        store.append("events", job_event(JOB_STARTED, row.job_id, row.name, row.stage))
        env = JobEnv(store, runtime_chooser(_factory, connection_for, check_address))
        result = to_jsonable_python(run_job(row.kind, env, row.args))
    except Exception as exc:  # the job failed: recorded, and the project accepts writes again
        log.info("job %s of %s failed: %s", row.job_id, row.project.slug, exc)
        lost_db = isinstance(exc, DatabaseError)
        _end(row, FAILED, error=f"{type(exc).__name__}: {exc}", fail_checkpoint=lost_db)
    else:
        _end(row, DONE, result=result)


def _cut_off(row: m.JobRow, reason: str) -> bool:
    """End a ``running`` row whose process is gone; whether the job was cut off. The row is
    claimed first (``FOR UPDATE SKIP LOCKED``, then checked still ``running``), so two processes
    never record it twice. If its end event was written before the process stopped, the row
    ends as that event says (``False``), and a failure recorded only in part (a cut-off, or a
    job's own error whose process stopped before the checkpoint was failed) fails its checkpoint
    now with the event's error; otherwise the job is recorded as cut off
    (:func:`~literate.api.jobs.record_cut_off`) and the row ends ``failed``."""
    with transaction.atomic():
        claimed = (
            m.JobRow.objects.select_for_update(skip_locked=True)
            .select_related("project")
            .filter(pk=row.pk, state=RUNNING)
            .first()
        )
        if claimed is None:
            return False  # another process has it, or it has ended
        store = _open(claimed)
        ended = _ending(store, claimed.job_id)
        if ended is not None:
            error = ended.data.get("error")
            if ended.kind == JOB_FAILED and error:
                # the end was recorded only in part: nothing says its checkpoint was failed, so
                # it is failed now with the event's own error, whatever that was (#513)
                fail_drafting(store, claimed.kind, claimed.stage, str(error))
            state = DONE if ended.kind == JOB_DONE else FAILED
            claimed.state, claimed.error, claimed.ended = state, error, timezone.now()
            claimed.save(update_fields=["state", "error", "ended"])
            return False
        record_cut_off(store, claimed.kind, claimed.job_id, claimed.name, claimed.stage, reason)
        claimed.state, claimed.error, claimed.ended = FAILED, reason, timezone.now()
        claimed.save(update_fields=["state", "error", "ended"])
    log.warning("job %s of %s was cut off: recorded as failed", row.job_id, row.project.slug)
    return True


def _cut_off_each(rows: Any, reason: str) -> list[str]:
    """:func:`_cut_off` every row; one that cannot be recorded is logged and skipped, so the
    others are still freed."""
    cut: list[str] = []
    for row in rows:
        try:
            if not _cut_off(row, reason):
                continue
        except Exception:
            log.exception("could not record job %s of %s as cut off", row.job_id, row.project.slug)
            connections.close_all()
            with contextlib.suppress(Exception):  # free the project even so
                m.JobRow.objects.filter(pk=row.pk, state=RUNNING).update(
                    state=FAILED, error=reason, ended=timezone.now()
                )
        cut.append(f"{row.project.slug}/{row.job_id}")
    return cut


def recover(reason: str = CUT_OFF) -> list[str]:
    """Fail every job cut off by a stopped worker and send the queued ones again; the cut-off
    jobs as ``<slug>/<job id>``. Run when the worker starts. A project that cannot be recovered
    does not stop the others."""
    rows = m.JobRow.objects.filter(state=RUNNING).select_related("project").order_by("pk")
    cut = _cut_off_each(list(rows), reason)
    for pk in m.JobRow.objects.filter(state=QUEUED).order_by("pk").values_list("pk", flat=True):
        try:
            run.delay(pk)
        except Exception:
            log.exception("could not send queued job row %s again", pk)
    return cut


NOT_RUN = "not run: this job was queued on the stack this data was copied from"
"""The error of a queued job ended by :func:`fail_queued`."""


def fail_queued(reason: str = NOT_RUN) -> tuple[list[str], list[str]]:
    """End every ``queued`` job without running it (#532): for data copied from another stack,
    before the worker starts. Returns the jobs ended, and those whose row ended but whose end
    could not be recorded, each as ``<slug>/<job id>``.

    A job is ended as a cut-off one is (:func:`~literate.api.jobs.record_cut_off`): ``job.failed``
    with ``reason``, the checkpoint it left ``drafting`` failed with it, and the row ``failed``,
    so no job is left queued with no end and no checkpoint stays drafting with nothing at work.
    One whose end event is already written (the broker could not be reached when it was queued)
    gets no second event; its checkpoint and row are still failed. When the end cannot be
    recorded the row alone is failed, so the job cannot run here, and the job is in the second
    list. A row another process holds, or one that cannot be changed at all, stays ``queued``:
    the caller must look for those (``failqueuedjobs`` exits non-zero on any)."""
    ended: list[str] = []
    unrecorded: list[str] = []
    for pk in m.JobRow.objects.filter(state=QUEUED).order_by("pk").values_list("pk", flat=True):
        name = f"job row {pk}"
        try:
            with transaction.atomic():
                row = (
                    m.JobRow.objects.select_for_update(skip_locked=True)
                    .select_related("project")
                    .filter(pk=pk, state=QUEUED)
                    .first()
                )
                if row is None:
                    continue
                name = f"{row.project.slug}/{row.job_id}"
                store = _open(row)
                error = reason
                written = _ending(store, row.job_id)
                if written is None:
                    record_cut_off(store, row.kind, row.job_id, row.name, row.stage, reason)
                else:  # its end is written: only the checkpoint and the row are left
                    fail_drafting(store, row.kind, row.stage, reason)
                    error = str(written.data.get("error") or reason)  # as the log has it
                row.state, row.error, row.ended = FAILED, error, timezone.now()
                row.save(update_fields=["state", "error", "ended"])
        except Exception:
            log.exception("could not record %s as not run", name)
            connections.close_all()
            try:  # it must not run on this stack even so
                changed = m.JobRow.objects.filter(pk=pk, state=QUEUED).update(
                    state=FAILED, error=reason, ended=timezone.now()
                )
            except Exception:
                log.exception("could not end %s at all: it is still queued", name)
                continue
            if changed:
                unrecorded.append(name)
            continue
        ended.append(name)
    return ended, unrecorded


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap_lost(hostname: str, reason: str = CUT_OFF) -> list[str]:
    """Fail the jobs this worker (``hostname``) was running in a pool process that has died (killed
    for memory, a crash): Celery replaces the process, but the worker itself does not restart, so
    :func:`recover` does not run. Called each time the worker starts a pool process."""
    lost = []
    rows = m.JobRow.objects.filter(state=RUNNING, worker__startswith=f"{hostname}:")
    for row in rows.select_related("project").order_by("pk"):
        pid = (row.worker or "").split(":")[1]
        if pid.isdigit() and not _alive(int(pid)):
            lost.append(row)
    return _cut_off_each(lost, reason)


@worker_ready.connect  # type: ignore[untyped-decorator]
def _on_worker_ready(**_: Any) -> None:
    """The worker has started: no job can be running in it yet."""
    try:
        recover()
    finally:
        with contextlib.suppress(Exception):
            connections.close_all()  # not shared with the pool's processes


@worker_process_init.connect  # type: ignore[untyped-decorator]
def _on_pool_process_start(**_: Any) -> None:
    """A pool process has started, perhaps in place of one that died mid-job."""
    try:
        reap_lost(socket.gethostname())
    except Exception:
        log.exception("could not look for jobs lost with a pool process")
    finally:
        with contextlib.suppress(Exception):
            connections.close_all()
