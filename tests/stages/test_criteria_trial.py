"""Trying the draft criteria on the person's own papers before scoping is approved (H7-2a, #351)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.protocol import Criterion, Protocol, protocol_to_yaml
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.criteria_trial import (
    CRITERIA_TRIED,
    check_trial,
    latest_criteria_trial,
    try_criteria,
)
from literate.tools.allowlists import READ_TOOLS
from tests.stages.test_filter import HUMAN, PAPERS, PROTOCOL, _output

BAD = {"checks": [], "reason": "x"}


def _at_scoping_review(
    flow: ProjectFlow, protocol: Protocol = PROTOCOL, papers: Any = PAPERS
) -> None:
    flow.approve("project", by=HUMAN)
    for paper in papers:
        flow.store.write_paper(paper)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(protocol))
    flow.submit("scoping", by="scoping-agent")


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _at_scoping_review(flow)
    return flow


def _runtime(flow: ProjectFlow, turns: dict[str, FakeTurn], budget: float = 5.0) -> Any:
    tracker = CostTracker(flow.store, budget_usd=budget)

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        for paper, turn in turns.items():
            if f"Paper id: {paper}\n" in first:
                return turn
        return FakeTurn.final(_output())

    return FakeRuntime(script, tracker, model="fake-1"), tracker


def test_a_trial_screens_the_papers_and_records_no_decision(flow: ProjectFlow) -> None:
    runtime, tracker = _runtime(flow, {"p-text": FakeTurn.final(_output(e1="met"))})
    trial = try_criteria(flow, runtime, tracker)
    assert trial.protocol_version == 1 and trial.stopped is None
    assert [(r.paper_id, r.decision, r.criterion) for r in trial.rows] == [
        ("p-abs", "include", "I1,E1"),
        ("p-text", "exclude", "E1"),
    ]
    assert trial.rows[0].title == "A long-context benchmark"
    assert all(t.output_rules is not None for t in runtime.tasks)  # excluded_by checked (H8-12)
    assert [c["id"] for c in trial.rows[1].checks] == ["I1", "E1"]
    assert flow.store.read("decisions") == []
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("scoping", "awaiting_review")
    events = flow.store.read("events")
    tried = [e for e in events if e.kind == CRITERIA_TRIED]
    assert len(tried) == 1 and tried[0].stage == "scoping"
    assert tried[0].data["rows"][1]["decision"] == "exclude"
    runs = [e for e in events if e.kind == "agent.run"]
    assert len(runs) == 2 and all(e.stage == "scoping" for e in runs)
    costs = flow.store.read("costs")
    assert costs and all(c.stage == "scoping" for c in costs)
    assert all(t.stage == "scoping" for t in runtime.tasks)
    offered = {spec.name for spec in runtime.tasks[0].tools}
    assert offered and offered <= READ_TOOLS
    assert len(runtime.tasks) == 2
    assert "Evaluates an LLM" in runtime.tasks[0].messages[0].content


def test_a_paper_the_agent_cannot_judge_is_listed_with_why(flow: ProjectFlow) -> None:
    runtime, tracker = _runtime(flow, {"p-abs": FakeTurn.final(BAD)})
    trial = try_criteria(flow, runtime, tracker)
    first, second = trial.rows
    assert first.paper_id == "p-abs" and first.decision is None
    assert first.reason.startswith("not judged: invalid_output")
    assert second.decision == "include"
    assert len(runtime.tasks) == 3  # p-abs tried twice, as screening retries (H7-1)


def test_a_failed_call_is_retried_once(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    tries = 0

    def script(messages: list[Any]) -> FakeTurn:
        nonlocal tries
        if "Paper id: p-abs\n" in messages[0].content and len(messages) == 1:
            tries += 1
        if "Paper id: p-abs\n" in messages[0].content and tries == 1:
            return FakeTurn.failure("HTTP 500")
        return FakeTurn.final(_output())

    trial = try_criteria(flow, FakeRuntime(script, tracker, model="fake-1"), tracker)
    assert [r.decision for r in trial.rows] == ["include", "include"] and tries == 2


def test_scoping_notes_are_not_given_to_the_screener(flow: ProjectFlow) -> None:
    flow.send_back("scoping", "NOTE-FOR-THE-DRAFTER", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(PROTOCOL))
    flow.submit("scoping", by="scoping-agent")
    runtime, tracker = _runtime(flow, {})
    try_criteria(flow, runtime, tracker, max_papers=1)
    assert "NOTE-FOR-THE-DRAFTER" not in runtime.tasks[0].system


def test_max_papers_caps_the_trial(flow: ProjectFlow) -> None:
    runtime, tracker = _runtime(flow, {})
    trial = try_criteria(flow, runtime, tracker, max_papers=1)
    assert [r.paper_id for r in trial.rows] == ["p-abs"]
    with pytest.raises(ValueError):
        try_criteria(flow, runtime, tracker, max_papers=0)


def test_no_budget_stops_before_any_call(flow: ProjectFlow) -> None:
    runtime, tracker = _runtime(flow, {}, budget=0.0)
    trial = try_criteria(flow, runtime, tracker)
    assert trial.rows == () and trial.stopped == "budget" and runtime.tasks == []
    assert latest_criteria_trial(flow.store) is not None


def test_a_budget_stop_keeps_the_papers_done(flow: ProjectFlow) -> None:
    # a fake gpt-4o call is estimated at about $0.0444 before it runs, costs $0.00075: $0.0448 lets
    # the first call run and refuses the second
    tracker = CostTracker(flow.store, budget_usd=0.0448)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="gpt-4o")
    trial = try_criteria(flow, runtime, tracker)
    assert trial.stopped == "budget"
    assert [r.paper_id for r in trial.rows] == ["p-abs"] and trial.rows[0].decision == "include"


def test_the_latest_trial_knows_when_a_newer_draft_exists(flow: ProjectFlow) -> None:
    assert latest_criteria_trial(flow.store) is None
    runtime, tracker = _runtime(flow, {})
    try_criteria(flow, runtime, tracker)
    view = latest_criteria_trial(flow.store)
    assert view is not None and view.current and view.trial.protocol_version == 1
    flow.send_back("scoping", "drop E1", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(PROTOCOL))
    flow.submit("scoping", by="scoping-agent")
    view = latest_criteria_trial(flow.store)
    assert view is not None and not view.current


def test_refusals_write_nothing(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    runtime, tracker = _runtime(flow, {})
    with pytest.raises(TransitionError, match="awaits review"):
        try_criteria(flow, runtime, tracker)  # still at project
    empty = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    _at_scoping_review(empty, papers=())
    with pytest.raises(TransitionError, match="library is empty"):
        check_trial(empty)
    bare = ProjectFlow.create(tmp_path, "bare", "Bare", "scoping")
    no_criteria = PROTOCOL.model_copy(update={"inclusion": (), "exclusion": ()})
    _at_scoping_review(bare, protocol=no_criteria)
    with pytest.raises(TransitionError, match="no inclusion or exclusion criteria"):
        check_trial(bare)
    for project in (flow, empty, bare):
        assert not [
            e for e in project.store.read("events") if e.kind in (CRITERIA_TRIED, "agent.run")
        ]


def test_criteria_from_the_draft_not_an_adopted_protocol(flow: ProjectFlow) -> None:
    changed = PROTOCOL.model_copy(
        update={"exclusion": (Criterion(id="E1", text="Includes a who-was-told ledger"),)}
    )
    flow.send_back("scoping", "rewrite E1", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(changed))
    flow.submit("scoping", by="scoping-agent")
    runtime, tracker = _runtime(flow, {})
    trial = try_criteria(flow, runtime, tracker, max_papers=1)
    assert trial.protocol_version == 2
    assert "Includes a who-was-told ledger" in runtime.tasks[0].messages[0].content
