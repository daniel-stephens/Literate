"""Background jobs with an audit trail (issue H2-1b)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from literate.core.jobs import JOB_DONE, JOB_FAILED, JOB_QUEUED, JOB_STARTED, JobRunner
from literate.core.models import Event
from literate.core.store import ProjectStore


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


def test_jobs_run_in_order_on_one_thread(store: ProjectStore) -> None:
    seen: list[tuple[int, str]] = []

    def job(n: int) -> int:
        seen.append((n, threading.current_thread().name))
        return n * 10

    with JobRunner(store, stage="gather.upload") as runner:
        ids = [runner.submit(f"job {n}", lambda n=n: job(n)) for n in range(3)]
        outcomes = runner.wait()
    assert [o.id for o in outcomes] == ids == ["job-0001", "job-0002", "job-0003"]
    assert [o.result for o in outcomes] == [0, 10, 20] and all(o.ok for o in outcomes)
    assert [n for n, _ in seen] == [0, 1, 2]
    assert {name for _, name in seen} == {"literate-jobs"}  # not the caller's thread
    events = store.read("events")
    assert all(e.stage == "gather.upload" for e in events)
    by_job = {job_id: [e.kind for e in events if e.data["job_id"] == job_id] for job_id in ids}
    for kinds in by_job.values():
        assert kinds == [JOB_QUEUED, JOB_STARTED, JOB_DONE]


def test_a_failing_job_does_not_stop_the_next(store: ProjectStore) -> None:
    def boom() -> None:
        raise ValueError("bad file")

    with JobRunner(store) as runner:
        runner.submit("first", boom)
        runner.submit("second", lambda: "ok")
        first, second = runner.wait()
    assert not first.ok and first.error == "ValueError: bad file"
    assert isinstance(first.exception, ValueError)
    assert second.ok and second.result == "ok"
    failed = [e for e in store.read("events") if e.kind == JOB_FAILED]
    assert [e.data for e in failed] == [
        {"job_id": "job-0001", "name": "first", "error": "ValueError: bad file"}
    ]


def test_wait_with_nothing_and_closed_runner(store: ProjectStore) -> None:
    runner = JobRunner(store)
    assert runner.wait() == []
    runner.close()
    with pytest.raises(RuntimeError, match="closed"):
        runner.submit("late", lambda: None)
    assert store.read("events") == []


def test_event_log_failure_does_not_hang(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = store.append

    def flaky(log: str, record: object) -> None:
        if getattr(record, "kind", "") == JOB_STARTED:
            raise OSError("disk full")
        real(log, record)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "append", flaky)
    with JobRunner(store) as runner:
        runner.submit("job", lambda: 1)
        (outcome,) = runner.wait()
    assert not outcome.ok and "disk full" in (outcome.error or "")


def test_a_running_job_holds_the_lock(store: ProjectStore) -> None:
    """A job's own store writes never interleave with job.queued from the caller's thread."""
    started = threading.Event()

    def slow_writer() -> None:
        started.set()
        time.sleep(0.2)
        store.append("events", Event(kind="test.write", data={}))

    with JobRunner(store) as runner:
        runner.submit("slow", slow_writer)
        assert started.wait(5)
        runner.submit("second", lambda: None)  # blocks until the slow job is done
        runner.wait()
    kinds = [(e.kind, e.data.get("job_id")) for e in store.read("events")]
    assert kinds.index(("test.write", None)) < kinds.index((JOB_QUEUED, "job-0002"))


def test_system_exit_in_a_job_is_recorded(store: ProjectStore) -> None:
    def leave() -> None:
        raise SystemExit(3)

    with JobRunner(store) as runner:
        runner.submit("leave", leave)
        runner.submit("after", lambda: "ok")
        first, second = runner.wait()
    assert not first.ok and first.error == "SystemExit: 3"
    assert second.ok and second.result == "ok"
    failed = [e.data for e in store.read("events") if e.kind == JOB_FAILED]
    assert failed == [{"job_id": "job-0001", "name": "leave", "error": "SystemExit: 3"}]


def test_on_finish_runs_after_the_outcome_is_recorded(store: ProjectStore) -> None:
    seen: list[tuple[bool, list[str]]] = []

    def finished(outcome: object) -> None:
        kinds = [e.kind for e in store.read("events")]
        seen.append((getattr(outcome, "ok", None) is True, kinds))
        raise RuntimeError("ignored")

    with JobRunner(store) as runner:
        runner.submit("job", lambda: 1, on_finish=finished)
        runner.submit("after", lambda: 2)
        outcomes = runner.wait()
    assert [o.ok for o in outcomes] == [True, True]  # a failing callback stops nothing
    ((ok, kinds),) = seen
    assert ok and kinds[-1] == JOB_DONE


def test_after_job_runs_on_the_worker_after_each_job(store: ProjectStore) -> None:
    calls: list[tuple[str, str]] = []

    def after() -> None:
        calls.append((threading.current_thread().name, store.read("events")[-1].kind))
        raise RuntimeError("ignored")

    with JobRunner(store, after_job=after) as runner:
        runner.submit("ok", lambda: 1)
        runner.submit("fails", lambda: 1 / 0)
        assert [o.ok for o in runner.wait()] == [True, False]
    assert calls == [("literate-jobs", JOB_DONE), ("literate-jobs", JOB_FAILED)]


def test_ids_continue_across_runners(store: ProjectStore) -> None:
    with JobRunner(store) as first:
        first.submit("a", lambda: None)
        first.submit("b", lambda: None)
    with JobRunner(store) as second:  # a restart, or the next CLI command
        assert second.submit("c", lambda: None) == "job-0003"
    queued = [e.data["job_id"] for e in store.read("events") if e.kind == JOB_QUEUED]
    assert queued == ["job-0001", "job-0002", "job-0003"]


def test_two_live_runners_on_one_project_never_share_an_id(store: ProjectStore) -> None:
    api = JobRunner(store)
    try:
        assert api.submit("api job", lambda: None) == "job-0001"
        api.wait()
        with JobRunner(store) as upload:  # upload runs its own runner beside the API's
            assert upload.submit("upload", lambda: None) == "job-0002"
        assert api.submit("api again", lambda: None) == "job-0003"
        api.wait()
    finally:
        api.close()


def test_each_job_records_its_own_stage(store: ProjectStore) -> None:
    with JobRunner(store, stage="scoping") as runner:
        runner.submit("default", lambda: None)
        runner.submit("filter run", lambda: None, stage="filter")
    stages = {
        (e.data["name"], e.kind): e.stage for e in store.read("events") if e.kind.startswith("job.")
    }
    assert {stages[("default", k)] for k in (JOB_QUEUED, "job.started", "job.done")} == {"scoping"}
    assert {stages[("filter run", k)] for k in (JOB_QUEUED, "job.started", "job.done")} == {
        "filter"
    }


def test_runners_submitting_at_once_get_distinct_ids(store: ProjectStore) -> None:
    runners = [JobRunner(store) for _ in range(4)]
    ids: list[str] = []
    start = threading.Barrier(len(runners))

    def submit(runner: JobRunner) -> None:
        start.wait()
        for n in range(5):
            ids.append(runner.submit(f"job {n}", lambda: None))

    threads = [threading.Thread(target=submit, args=(r,)) for r in runners]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for runner in runners:
        runner.close()
    assert len(ids) == len(set(ids)) == 20
