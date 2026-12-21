"""Filtering begins with a calibration; approval follows the bundle's human checks (H3-2c)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.calibration import CALIBRATION_DONE, calibration_sample, checks_due
from literate.core.decisions import latest_agent_decisions
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import PaperRecord
from literate.core.review_types import get_bundle
from literate.core.store import ProjectStore
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.filter import run_filter
from tests.stages.test_filter import HUMAN, _output, _to_filter

MANY = tuple(PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}") for n in range(23))


def _flow(
    tmp_path: Path, review_type: str = "scoping", papers: tuple[PaperRecord, ...] = MANY
) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "gates", "Gates", review_type)
    _to_filter(flow, start=False, papers=papers)
    return flow


def _decide_all(flow: ProjectFlow, papers: list[str], decision: str = "include") -> None:
    flow.decide([(p, decision, "I1", "a person's check") for p in papers], by=HUMAN)


def _run(flow: ProjectFlow, verdicts: dict[str, dict[str, Any]] | None = None) -> Any:
    """Run the filter; each paper gets ``verdicts[paper]`` (default: include)."""
    tracker = CostTracker(flow.store, budget_usd=5.0)
    seen: list[str] = []

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        paper = first.split("Paper id: ", 1)[1].split("\n", 1)[0]
        seen.append(paper)
        return FakeTurn.final((verdicts or {}).get(paper, _output()))

    runtime = FakeRuntime(script, tracker)
    return run_filter(flow, runtime, tracker), runtime, seen


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


# ---- calibration first ---------------------------------------------------------------------------


def test_no_agent_call_until_the_sample_is_labelled(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    sample = calibration_sample(flow.store)
    _decide_all(flow, sample[:5])
    outcome, runtime, _ = _run(flow)
    assert not outcome.ok and outcome.stop_reason == "needs_labels" and runtime.tasks == []
    assert outcome.missing == tuple(sample[5:])
    assert outcome.reason is not None and "15 of 20 calibration papers" in outcome.reason
    assert flow.machine.status == "drafting" and _events(flow, "stage.fail") == []


def test_the_sample_is_screened_first_and_the_calibration_recorded(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    sample = calibration_sample(flow.store)
    _decide_all(flow, sample)
    outcome, _, seen = _run(flow, {sample[0]: _output(e1="met")})
    assert outcome.ok and outcome.screened == 23
    assert seen[:20] == sample and set(seen[20:]) == {p.id for p in MANY} - set(sample)
    (done,) = _events(flow, CALIBRATION_DONE)
    assert done.data["protocol_version"] == 1 and done.data["sample"] == sample
    assert done.data["n"] == 20 and done.data["agreement"] == pytest.approx(0.95)
    assert done.data["disagreements"] == 1
    # recorded after the sample's screenings and before the rest: count the agent runs before it
    events = flow.store.read("events")
    runs_before = sum(e.kind == "agent.run" for e in events[: events.index(done)])
    assert runs_before == 20


def test_the_calibration_is_recorded_once_per_send_back(tmp_path: Path) -> None:
    small = MANY[:3]
    flow = _flow(tmp_path, papers=small)
    _decide_all(flow, [p.id for p in small])
    assert _run(flow)[0].ok
    assert len(_events(flow, CALIBRATION_DONE)) == 1
    flow.send_back("filter", "look again", by=HUMAN)
    assert _run(flow)[0].ok
    assert len(_events(flow, CALIBRATION_DONE)) == 2  # a new calibration for the new screening


# ---- checks due by bundle ------------------------------------------------------------------------


def _screened(flow: ProjectFlow, verdicts: dict[str, dict[str, Any]]) -> None:
    _decide_all(flow, calibration_sample(flow.store))
    assert _run(flow, verdicts)[0].ok


def _human_only_on_sample(flow: ProjectFlow) -> list[str]:
    return [p for p in flow.store.list_papers() if p not in calibration_sample(flow.store)]


@pytest.mark.parametrize("review_type", ["scoping", "systematic"])
def test_every_unchecked_decision_is_due_for_scoping_and_systematic(
    tmp_path: Path, review_type: str
) -> None:
    flow = _flow(tmp_path, review_type)
    rest = _human_only_on_sample(flow)
    _screened(flow, {rest[0]: _output(e1="met"), rest[1]: _output(i1="unclear")})
    assert checks_due(flow.store) == rest  # include, exclude and unsure all need a person


def test_rapid_checks_a_seeded_spot_sample(tmp_path: Path) -> None:
    flow = _flow(tmp_path, "rapid")
    rapid = get_bundle("rapid")
    assert rapid.agent_may_exclude_alone and rapid.checks.fraction == 0.2
    sample = calibration_sample(flow.store)
    assert len(sample) == rapid.calibration_size == 10
    _screened(flow, {})
    due = checks_due(flow.store)
    # ceil(0.2 * 23) = 5 papers drawn from all agent decisions; the labelled ones are checked
    from literate.core.calibration import spot_check_sample

    drawn = spot_check_sample(flow.store, list(latest_agent_decisions(flow.store)), 0.2)
    assert len(drawn) == 5
    assert due == [p for p in flow.store.list_papers() if p in drawn and p not in sample]


def test_unsure_and_includes_lets_excludes_stand_when_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = _flow(tmp_path)
    rest = _human_only_on_sample(flow)
    _screened(flow, {rest[0]: _output(e1="met"), rest[1]: _output(i1="unclear")})
    lenient = get_bundle("scoping").model_copy(update={"agent_may_exclude_alone": True})
    monkeypatch.setattr(ProjectStore, "settings", property(lambda self: lenient))
    assert checks_due(flow.store) == rest[1:]  # the agent's exclude stands; include, unsure due


# ---- the approval gate ---------------------------------------------------------------------------


def test_approval_waits_for_the_checks_then_passes(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow, {})
    events = len(flow.store.read("events"))
    with pytest.raises(TransitionError, match=r"3 decisions need a person's check \(p-"):
        flow.approve("filter", by=HUMAN)
    assert len(flow.store.read("events")) == events and flow.machine.status == "awaiting_review"
    _decide_all(flow, checks_due(flow.store), "exclude")
    flow.approve("filter", by=HUMAN)
    assert flow.machine.current_checkpoint == "review"


def test_approval_refuses_an_incomplete_calibration(tmp_path: Path) -> None:
    from literate.core.models import Decision

    flow = _flow(tmp_path, papers=MANY[:3])
    flow.start_drafting("filter", by="filter-agent")
    _decide_all(flow, [p.id for p in MANY[:3]])  # people decided all
    agent = Decision(
        paper_id="p-00",
        stage="filter",
        decision="include",
        criterion="I1,E1",
        reason="agent",
        confidence=0.9,
        by="filter-agent",
        protocol_version=1,
    )
    flow.store.append("decisions", agent)  # the agent screened one (a run cut short)
    flow.submit("filter", by="filter-agent")
    with pytest.raises(
        TransitionError,
        match=r"calibration is incomplete \(3 of 3 labelled .* 1 .*still open: p-0[12], p-0[12]\)",
    ):
        flow.approve("filter", by=HUMAN)


def test_approval_refuses_a_paper_added_after_the_screening(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=MANY[:3])
    _screened(flow, {})
    flow.store.write_paper(PaperRecord(id="p-late", title="Uploaded after the screening"))
    with pytest.raises(TransitionError, match=r"1 papers have no decision \(p-late\)"):
        flow.approve("filter", by=HUMAN)


def test_an_empty_library_approves(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=())
    assert _run(flow)[0].ok
    flow.approve("filter", by=HUMAN)
    assert flow.machine.current_checkpoint == "review"


# ---- calibration skipped (the owner's request of 2026-12-14) -------------------------------------


def test_skipping_the_calibration_screens_every_paper_at_once(tmp_path: Path) -> None:
    from literate.core.calibration import calibration_report, calibration_skipped

    flow = _flow(tmp_path)
    flow.skip_calibration(HUMAN)
    flow.skip_calibration(HUMAN)  # already skipped: nothing more is recorded
    skips = _events(flow, "calibration.skipped")
    assert [(e.by, e.data) for e in skips] == [(HUMAN, {"protocol_version": 1, "skipped": True})]
    assert calibration_sample(flow.store) == []
    outcome, _, seen = _run(flow)
    assert outcome.ok and outcome.stop_reason == "completed"  # no labels were asked for
    assert sorted(seen) == [p.id for p in MANY]
    assert _events(flow, CALIBRATION_DONE) == []  # nothing was measured, so nothing is claimed
    assert calibration_report(flow.store).n == 0 and calibration_skipped(flow.store) is not None
    # the bundle's human checks still apply before approving
    with pytest.raises(TransitionError, match="need a person's check"):
        flow.approve("filter", by=HUMAN)
    _decide_all(flow, checks_due(flow.store))
    flow.approve("filter", by=HUMAN)
    assert flow.machine.current_checkpoint == "review"


def test_taking_the_skip_back_before_the_agent_screens(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    flow.skip_calibration(HUMAN)
    flow.skip_calibration(HUMAN, skip=False)
    assert len(calibration_sample(flow.store)) == 20
    outcome, runtime, _ = _run(flow)
    assert outcome.stop_reason == "needs_labels" and runtime.tasks == []


def test_the_skip_cannot_be_taken_back_once_the_agent_screened(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=MANY[:3])
    flow.skip_calibration(HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(lambda messages: FakeTurn.final(_output()), tracker)
    cut = run_filter(flow, runtime, tracker, max_papers=1)  # a run cut short: one paper screened
    assert cut.stop_reason == "unscreened" and len(latest_agent_decisions(flow.store)) == 1
    with pytest.raises(TransitionError, match="send filter back to calibrate"):
        flow.skip_calibration(HUMAN, skip=False)
    _run(flow)
    flow.send_back("filter", by=HUMAN, note="look again")  # drafting again, decisions voided
    flow.skip_calibration(HUMAN, skip=False)  # after a send-back the agent's screening is void
    assert len(calibration_sample(flow.store)) == 3


def test_skipping_is_refused_outside_an_open_filter(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=MANY[:3])
    with pytest.raises(ValueError):
        flow.skip_calibration("")
    flow.skip_calibration(HUMAN)
    _run(flow)  # awaiting review now
    with pytest.raises(TransitionError, match="awaiting_review"):
        flow.skip_calibration(HUMAN, skip=False)
