"""Every agent job kind and every priced run belongs to one of the seven tasks (#1057)."""

from __future__ import annotations

import literate.api.jobs  # noqa: F401  registers the job kinds
from literate.core.cost_estimate import RUNS
from literate.core.jobs import job_kinds
from literate.core.tasks import CHECKPOINTS, JOB_TASKS, RUN_TASKS, TASKS, task_of_job, task_of_run

NO_AGENT = {"ingest"}


def test_every_agent_job_kind_has_a_task() -> None:
    for kind in job_kinds():
        if kind in NO_AGENT or kind.startswith("test."):  # the test suite's own kinds
            continue
        if kind == "checkpoint.run":
            assert all(task_of_job(kind, {"checkpoint": c}) for c in CHECKPOINTS)
            continue
        assert kind in JOB_TASKS, kind
    assert set(JOB_TASKS.values()) | set(CHECKPOINTS.values()) <= set(TASKS)


def test_every_priced_run_with_an_agent_has_a_task() -> None:
    gone = {"gather.search", "gather.snowball"}  # taken out (#973): never run
    assert {run for run in RUNS if task_of_run(run) is None} <= gone
    assert set(RUN_TASKS.values()) <= set(TASKS)
    assert task_of_run("filter") == "screening" and task_of_job("fulltext.run", {}) == "fulltext"
