"""Learning from the person's overturns; re-screening with a new guide on request (H3-7a, #371)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.calibration import calibration_sample
from literate.core.flow import ProjectFlow
from literate.core.guide import write_guide
from literate.core.machine import TransitionError
from literate.core.overturns import (
    OVERTURN_BATCH,
    overturns,
    overturns_since_guide,
    stale_decisions,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.filter import check_rescreen, rescreen_with_guide, run_filter
from literate.stages.guide_agent import draft_guide
from tests.stages.test_filter import HUMAN, PAPERS, _output, _to_filter
from tests.stages.test_learning import MORE

RULE = {"criterion": "I1", "text": "Surveys do not evaluate an LLM.", "from_papers": []}


def _agent(flow: ProjectFlow) -> tuple[FakeRuntime, CostTracker]:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    return FakeRuntime([FakeTurn.final(_output())], tracker), tracker  # includes everything


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """Screened by the agent and awaiting review: 50 papers, the 20-paper sample labelled."""
    flow = ProjectFlow.create(tmp_path, "ovr", "Overturns", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    flow.decide([(p, "include", "I1", "fits") for p in calibration_sample(flow.store)], by=HUMAN)
    assert run_filter(flow, *_agent(flow)).ok
    return flow


def _outside(flow: ProjectFlow, n: int) -> list[str]:
    sample = set(calibration_sample(flow.store))
    return [p for p in flow.store.list_papers() if p not in sample][:n]


def test_overturns_are_later_different_decisions_outside_the_sample(flow: ProjectFlow) -> None:
    sample = calibration_sample(flow.store)
    flow.decide([(sample[0], "exclude", "I1", "changed my mind")], by=HUMAN)  # sample: not one
    papers = _outside(flow, 3)
    flow.decide(
        [(papers[0], "exclude", "I1", "a survey"), (papers[1], "exclude", "I1", "a survey")],
        by=HUMAN,
    )
    flow.decide(
        [(papers[2], "include", "I1", "agrees")], by=HUMAN
    )  # the same as the agent: not one
    found = overturns(flow.store)
    assert [(o.paper_id, o.agent, o.human, o.reason) for o in found] == [
        (papers[0], "include", "exclude", "a survey"),
        (papers[1], "include", "exclude", "a survey"),
    ]
    assert found[0].agent_guide is None


def test_overturns_since_the_latest_guide(flow: ProjectFlow) -> None:
    papers = _outside(flow, OVERTURN_BATCH)
    flow.decide([(p, "exclude", "I1", "a survey") for p in papers[:2]], by=HUMAN)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    flow.decide([(p, "exclude", "I1", "a survey") for p in papers[2:]], by=HUMAN)
    assert len(overturns(flow.store)) == OVERTURN_BATCH
    assert [o.paper_id for o in overturns_since_guide(flow.store)] == papers[2:]


def test_the_guide_agent_reads_the_overturns(flow: ProjectFlow) -> None:
    papers = _outside(flow, 2)
    flow.decide([(papers[0], "exclude", "I1", "a survey, not an evaluation")], by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(
        [FakeTurn.final({"rules": [{**RULE, "from_papers": [papers[0]]}]})], tracker
    )
    assert draft_guide(flow, runtime, tracker).ok
    message = runtime.tasks[0].messages[0].content
    assert "Where the person overturned the agent during screening:" in message
    assert f"- {papers[0]} (" in message
    assert (
        "no guide: the agent said include; the person decided exclude: a survey, not an" in message
    )
    assert papers[1] not in message.split("overturned the agent")[1]


def test_no_overturn_section_without_one(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    sample = calibration_sample(flow.store)
    runtime = FakeRuntime(
        [FakeTurn.final({"rules": [{**RULE, "from_papers": [sample[0]]}]})], tracker
    )
    draft_guide(flow, runtime, tracker)
    assert "overturned the agent" not in runtime.tasks[0].messages[0].content


def test_rescreen_reopens_and_screens_only_the_agents_own_stale_decisions(
    flow: ProjectFlow,
) -> None:
    overturned = _outside(flow, 2)
    flow.decide([(p, "exclude", "I1", "a survey") for p in overturned], by=HUMAN)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    stale = stale_decisions(flow.store)
    assert len(stale) == 50 - 20 - 2
    assert flow.machine.status == "awaiting_review"
    runtime, tracker = _agent(flow)
    outcome = rescreen_with_guide(flow, runtime, tracker, HUMAN)
    assert outcome.ok and outcome.screened == len(stale)
    screened = [
        t.messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0] for t in runtime.tasks
    ]
    assert sorted(screened) == sorted(stale)
    assert all("Surveys are out." in t.messages[0].content for t in runtime.tasks)
    reopen = [e for e in flow.store.read("events") if e.kind == "stage.reopen"][-1]
    assert reopen.by == HUMAN and "with screening guide v1" in reopen.data["note"]
    assert flow.machine.status == "awaiting_review" and stale_decisions(flow.store) == []


def test_rescreen_refusals_write_nothing(flow: ProjectFlow) -> None:
    with pytest.raises(TransitionError, match="no screening guide is adopted"):
        check_rescreen(flow, HUMAN)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    rescreen_with_guide(flow, *_agent(flow), HUMAN)
    with pytest.raises(
        TransitionError, match="every decision the agent made alone used the adopted"
    ):
        check_rescreen(flow, HUMAN)
    from literate.core.decisions import DecisionError

    with pytest.raises(DecisionError):
        check_rescreen(flow, "filter-agent")
    assert flow.machine.status == "awaiting_review"


def test_run_filter_without_rescreen_keeps_old_guide_decisions(flow: ProjectFlow) -> None:
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    flow.machine.reopen("filter", "carry on", by=HUMAN)
    runtime, tracker = _agent(flow)
    outcome: Any = run_filter(flow, runtime, tracker)
    assert outcome.ok and runtime.tasks == []
