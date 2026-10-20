"""A person's screening decisions at ``filter`` (H3-2a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.decisions import (
    FILTER_AGENT,
    DecisionError,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from tests.stages.test_filter import HUMAN, _to_filter


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_filter(flow, start=False)
    return flow


def test_decide_records_a_persons_decision(flow: ProjectFlow) -> None:
    (decision,) = flow.decide([("p-abs", "exclude", "I1, E1", "  not an  LLM study ")], by=HUMAN)
    assert decision.by == HUMAN and decision.stage == "filter" and decision.confidence == 1.0
    assert decision.criterion == "I1,E1" and decision.reason == "not an LLM study"
    assert decision.protocol_version == 1 and decision.checks == []
    assert flow.store.read("decisions") == [decision]
    assert latest_human_decisions(flow.store) == {"p-abs": decision}
    assert latest_agent_decisions(flow.store) == {}
    flow.decide([("p-text", "unsure", "manual", "cannot tell")], by=HUMAN)
    assert set(latest_human_decisions(flow.store)) == {"p-abs", "p-text"}


@pytest.mark.parametrize(
    ("row", "by", "message"),
    [
        (("p-nope", "include", "I1", "r"), HUMAN, "no paper 'p-nope'"),
        (("p-abs", "maybe", "I1", "r"), HUMAN, "decision must be one of"),
        (("p-abs", "include", "I9", "r"), HUMAN, "criterion 'I9'"),
        (("p-abs", "include", "I1,", "r"), HUMAN, "criterion 'I1,'"),
        (("p-abs", "include", "", "r"), HUMAN, "criterion ''"),
        (("p-abs", "include", "I1", "   "), HUMAN, "must not be blank"),
        (("p-abs", "include", "I1", "x" * 1001), HUMAN, "longer than 1000"),
        (("p-abs", "include", "I1", "r"), "agent", "human id"),
        (("p-abs", "include", "I1", "r"), FILTER_AGENT, "a person's id"),
        (("p-abs", "include", "I1", "r"), "literate-cli", "a person's id"),
    ],
)
def test_bad_decisions_are_refused(
    flow: ProjectFlow, row: tuple[str, str, str, str], by: str, message: str
) -> None:
    with pytest.raises(DecisionError, match=message):
        flow.decide([row], by=by)
    assert flow.store.read("decisions") == []


def test_one_bad_row_writes_nothing(flow: ProjectFlow) -> None:
    rows = [("p-abs", "include", "I1", "fits"), ("p-nope", "include", "I1", "fits")]
    with pytest.raises(DecisionError, match=r"row 2 \(p-nope\): no paper"):
        flow.decide(rows, by=HUMAN)
    assert flow.store.read("decisions") == []


def test_decide_only_at_filter(tmp_path: Path, flow: ProjectFlow) -> None:
    early = ProjectFlow.create(tmp_path / "e", "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="recorded at filter"):
        early.decide([("p-abs", "include", "I1", "r")], by=HUMAN)
    flow.store.update_meta(protocol_version=0)
    with pytest.raises(TransitionError, match="no adopted protocol"):
        flow.decide([("p-abs", "include", "I1", "r")], by=HUMAN)


def test_a_send_back_keeps_the_people_and_voids_the_agent(flow: ProjectFlow) -> None:
    from literate.core.models import Decision

    flow.decide([("p-abs", "include", "I1", "fits")], by=HUMAN)
    flow.start_drafting("filter", by=FILTER_AGENT)
    flow.store.append(
        "decisions",
        Decision(
            paper_id="p-text",
            stage="filter",
            decision="exclude",
            criterion="E1",
            reason="agent",
            confidence=0.7,
            by=FILTER_AGENT,
            protocol_version=1,
        ),
    )
    flow.submit("filter", by=FILTER_AGENT)
    assert set(latest_agent_decisions(flow.store)) == {"p-text"}
    flow.send_back("filter", "look again", by=HUMAN)
    assert latest_agent_decisions(flow.store) == {}
    assert set(latest_human_decisions(flow.store)) == {"p-abs"}
