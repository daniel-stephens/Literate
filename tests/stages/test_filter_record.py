"""The shared decision record, bulk confirm and the manual filter path (H3-3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.calibration import checks_due
from literate.core.decisions import (
    DecisionError,
    final_decisions,
    included_papers,
    latest_human_decisions,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import PaperRecord
from tests.stages.test_filter import HUMAN, _output
from tests.stages.test_filter_gates import MANY, _decide_all, _flow, _run

THREE = MANY[:3]


def _screened(tmp_path: Path, papers: tuple[PaperRecord, ...] = MANY) -> ProjectFlow:
    """23 papers: the 20-paper sample labelled include, the agent screened all (p-01 excluded)."""
    from literate.core.calibration import calibration_sample

    flow = _flow(tmp_path, papers=papers)
    _decide_all(flow, calibration_sample(flow.store))
    assert _run(flow, {"p-01": _output(e1="met")})[0].ok
    return flow


def test_the_final_decision_is_the_persons_else_the_agents(tmp_path: Path) -> None:
    flow = _screened(tmp_path)
    final = final_decisions(flow.store)
    assert list(final) == flow.store.list_papers()  # every paper, library order
    rest = checks_due(flow.store)
    assert {p for p, f in final.items() if f.source == "agent"} == set(rest)
    assert all(f.source == "person" for p, f in final.items() if p not in rest)
    flow.decide([(rest[0], "exclude", "E1", "overturned")], by=HUMAN)
    final = final_decisions(flow.store)
    assert final[rest[0]].source == "person" and final[rest[0]].decision.decision == "exclude"
    assert rest[0] not in included_papers(flow.store)
    assert included_papers(flow.store) == [
        p for p in flow.store.list_papers() if final[p].decision.decision == "include"
    ]


def test_confirm_copies_the_agents_decision_as_the_persons(tmp_path: Path) -> None:
    flow = _screened(tmp_path)
    rest = checks_due(flow.store)
    records, skipped = flow.confirm([rest[0]], by="lee")
    (record,) = records
    agent = final_decisions(flow.store)[rest[1]].decision  # still the agent's
    assert record.by == "lee" and record.paper_id == rest[0] and record.confidence == 1.0
    assert record.decision == "include" and record.criterion == agent.criterion
    assert record.reason == f"confirmed: {agent.reason}" and skipped == []
    assert checks_due(flow.store) == rest[1:]
    # --all skips what people have decided (the sample and rest[0])
    records, skipped = flow.confirm(None, by="lee")
    assert [r.paper_id for r in records] == rest[1:]
    assert set(skipped) == set(flow.store.list_papers()) - set(rest[1:])
    assert checks_due(flow.store) == []
    flow.approve("filter", by=HUMAN)
    assert flow.machine.current_checkpoint == "review"


def test_confirm_only_one_decision_value(tmp_path: Path) -> None:
    flow = _screened(tmp_path)
    records, skipped = flow.confirm(None, by="lee", only="exclude")
    assert records == [] and skipped == ["p-01"]  # p-01 is the only exclude, labelled already
    due = checks_due(flow.store)
    records, _ = flow.confirm(None, by="lee", only="include")
    assert [r.paper_id for r in records] == due and all(r.decision == "include" for r in records)
    assert checks_due(flow.store) == []


@pytest.mark.parametrize(
    ("papers", "by", "only", "error", "message"),
    [
        (["p-nope"], HUMAN, None, DecisionError, "no current agent decision to confirm for p-nope"),
        (["p-00"], "filter-agent", None, DecisionError, "a person's id"),
        (["p-00"], "agent", None, DecisionError, "human id"),
        (None, HUMAN, "maybe", DecisionError, "only must be"),
    ],
)
def test_confirm_refusals_write_nothing(
    tmp_path: Path,
    papers: list[str] | None,
    by: str,
    only: str | None,
    error: type[Exception],
    message: str,
) -> None:
    flow = _screened(tmp_path)
    before = len(flow.store.read("decisions"))
    with pytest.raises(error, match=message):
        flow.confirm(papers, by=by, only=only)
    assert len(flow.store.read("decisions")) == before


def test_confirm_only_at_filter(tmp_path: Path) -> None:
    early = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="recorded at filter"):
        early.confirm(None, by=HUMAN)


# ---- the manual path -----------------------------------------------------------------------------


def test_people_alone_screen_submit_and_approve(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=THREE)
    with pytest.raises(DecisionError, match=r"3 of 3 papers have no person's decision"):
        flow.submit_manual_filter(by=HUMAN)
    assert flow.machine.status == "not_started"
    flow.decide(
        [
            ("p-00", "include", "I1", "fits"),
            ("p-01", "exclude", "E1", "not English"),
            ("p-02", "unsure", "manual", "cannot tell"),
        ],
        by=HUMAN,
    )
    summary = flow.submit_manual_filter(by=HUMAN)
    assert summary == "filter (manual): 3 papers decided by people: 1 include, 1 exclude, 1 unsure"
    assert flow.machine.status == "awaiting_review"
    submit = [e for e in flow.store.read("events") if e.kind == "stage.submit"][-1]
    assert submit.by == HUMAN and submit.data["summary"] == summary
    flow.approve("filter", by=HUMAN)  # no agent decision: no calibration needed
    assert flow.machine.current_checkpoint == "review"
    assert included_papers(flow.store) == ["p-00"]


def test_manual_submit_refusals(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=THREE)
    _decide_all(flow, [p.id for p in THREE])
    with pytest.raises(DecisionError, match="human id"):
        flow.submit_manual_filter(by="agent")
    for agent_id in ("filter-agent", "literate-cli"):
        with pytest.raises(DecisionError, match="a person's id"):
            flow.submit_manual_filter(by=agent_id)
    assert flow.machine.status == "not_started"
    flow.submit_manual_filter(by=HUMAN)
    with pytest.raises(TransitionError, match="awaiting_review"):
        flow.submit_manual_filter(by=HUMAN)
    early = ProjectFlow.create(tmp_path / "e", "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="recorded at filter"):
        early.submit_manual_filter(by=HUMAN)


def test_a_manual_screening_after_a_failed_run(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=THREE)
    flow.start_drafting("filter", by="filter-agent")
    flow.fail("filter", "the agent gave up", by="filter-agent")
    _decide_all(flow, [p.id for p in THREE])
    flow.submit_manual_filter(by=HUMAN)  # drafts again from failed, then submits
    assert flow.machine.status == "awaiting_review"
    assert set(latest_human_decisions(flow.store)) == {p.id for p in THREE}


def test_confirm_counts_each_paper_once(tmp_path: Path) -> None:
    flow = _screened(tmp_path)
    paper = checks_due(flow.store)[0]
    records, _ = flow.confirm([paper, paper], by="lee")
    assert [r.paper_id for r in records] == [paper]
