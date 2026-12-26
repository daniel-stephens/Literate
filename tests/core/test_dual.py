"""Independent blind screening and adjudication (issue #384, H8-4a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.decisions import FILTER, FILTER_AGENT, DecisionError
from literate.core.dual import (
    REVEALED,
    adjudicate,
    agent_before_reveal,
    dual_ready,
    hidden_verdicts,
    phase_report,
)
from literate.core.flow import ProjectFlow
from literate.core.gates import APPROVAL_CHECKS, blocking_reason
from literate.core.machine import TransitionError
from literate.core.models import Decision, PaperRecord
from tests.stages.test_filter import HUMAN, _to_filter

SECOND = "riley"
"""A second named person who adjudicates."""
# agent's verdict, then the person's blind decision
FIXTURE = {
    "p1": ("include", "include"),
    "p2": ("include", "exclude"),
    "p3": ("exclude", "exclude"),
    "p4": ("exclude", "include"),
    "p5": ("unsure", "include"),
    "p6": ("exclude", "exclude"),
}


def project(tmp_path: Path, review_type: str = "systematic", slug: str = "sys") -> ProjectFlow:
    """A project at ``filter`` with papers p1-p6, none decided."""
    flow = ProjectFlow.create(tmp_path, slug, "Dual", review_type)
    papers = tuple(PaperRecord(id=p, title=f"Paper {p}", year=2024) for p in FIXTURE)
    _to_filter(flow, start=False, papers=papers)
    return flow


def agent_screens(flow: ProjectFlow, verdicts: dict[str, str], tag: str = "") -> None:
    """The filter agent's decisions, appended as the stage writes them."""
    for paper, value in verdicts.items():
        flow.store.append(
            "decisions",
            Decision(
                paper_id=paper,
                stage=FILTER,
                decision=value,  # type: ignore[arg-type]
                criterion="I1",
                reason=f"agent says {value}{tag}",
                confidence=0.8,
                by=FILTER_AGENT,
                protocol_version=flow.store.meta.protocol_version,
            ),
        )


def person_screens(flow: ProjectFlow, verdicts: dict[str, str], by: str = HUMAN) -> None:
    flow.decide([(p, v, "manual", "my own reading") for p, v in verdicts.items()], by=by)


def screened(tmp_path: Path) -> ProjectFlow:
    flow = project(tmp_path)
    agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})
    person_screens(flow, {p: h for p, (_, h) in FIXTURE.items()})
    return flow


def test_agreement_kappa_prevalence_and_recall_match_the_hand_computed_fixture(
    tmp_path: Path,
) -> None:
    flow = screened(tmp_path)
    report = phase_report(flow.store, FILTER)
    assert report.pairs == 6 and report.candidates == 6 and report.without_blind == ()
    assert report.agreement == pytest.approx(3 / 6)
    # agent marginals include 2, exclude 3, unsure 1; person include 3, exclude 3
    # pe = (2*3 + 3*3 + 1*0) / 36 = 15/36; kappa = (18/36 - 15/36) / (21/36) = 1/7
    assert report.kappa == pytest.approx(1 / 7)
    assert report.prevalence == pytest.approx(3 / 6)
    # final includes by the person: p1, p4, p5; the agent did not exclude p1 and p5
    assert report.final_includes == 3 and report.recall == pytest.approx(2 / 3)
    # unsure disagrees with include
    assert [(d.paper_id, d.agent, d.person) for d in report.disagreements] == [
        ("p2", "include", "exclude"),
        ("p4", "exclude", "include"),
        ("p5", "unsure", "include"),
    ]
    assert report.unsettled == 3


def test_a_rescreen_after_the_reveal_changes_nothing(tmp_path: Path) -> None:
    flow = screened(tmp_path)
    before = phase_report(flow.store, FILTER)
    agent_screens(flow, {"p2": "exclude", "p4": "include", "p5": "include"}, tag=" again")
    assert phase_report(flow.store, FILTER) == before
    person_screens(flow, {"p2": "include"})  # after seeing the verdict: not blind
    assert flow.store.read("decisions")[-1].blind is False
    assert phase_report(flow.store, FILTER).disagreements == before.disagreements


def test_the_server_sets_blind_and_logs_one_reveal_per_paper(tmp_path: Path) -> None:
    flow = project(tmp_path)
    agent_screens(flow, {"p1": "include"})
    person_screens(flow, {"p1": "exclude", "p2": "include"})
    p1, p2 = flow.store.read("decisions")[-2:]
    assert p1.blind and p2.blind  # p2: the agent has not screened it at all
    reveals = [e for e in flow.store.read("events") if e.kind == REVEALED]
    assert [(e.stage, e.data, e.by) for e in reveals] == [
        (FILTER, {"paper_id": "p1", "protocol_version": 1}, HUMAN)
    ]
    person_screens(flow, {"p1": "include"})
    assert flow.store.read("decisions")[-1].blind is False
    assert len([e for e in flow.store.read("events") if e.kind == REVEALED]) == 1


def test_a_verdict_given_after_the_blind_decision_is_compared_as_first_given(
    tmp_path: Path,
) -> None:
    flow = project(tmp_path)
    person_screens(flow, {"p1": "include"})
    agent_screens(flow, {"p1": "exclude"})
    agent_screens(flow, {"p1": "include"}, tag=" again")
    assert agent_before_reveal(flow.store)["p1"].decision == "exclude"
    assert [d.paper_id for d in phase_report(flow.store, FILTER).disagreements] == ["p1"]


def test_verdicts_stay_hidden_until_the_person_decides(tmp_path: Path) -> None:
    flow = project(tmp_path)
    agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})
    assert hidden_verdicts(flow.store, FILTER) == set(FIXTURE)
    person_screens(flow, {"p1": "include"})
    assert hidden_verdicts(flow.store, FILTER) == set(FIXTURE) - {"p1"}


def test_an_adjudication_settles_a_disagreement_and_may_be_a_second_person(
    tmp_path: Path,
) -> None:
    flow = screened(tmp_path)
    flow.start_drafting(FILTER, by=HUMAN)
    record = adjudicate(flow.store, FILTER, "p4", "exclude", "I1", "not an LLM", by=SECOND)
    assert (record.role, record.by, record.blind) == ("adjudicate", SECOND, False)
    report = phase_report(flow.store, FILTER)
    settled = {d.paper_id: d for d in report.disagreements}["p4"]
    assert settled.settled and settled.adjudicated_by == SECOND
    assert report.unsettled == 2
    assert report.final_includes == 2 and report.recall == pytest.approx(1.0)  # p4 now excluded


def test_adjudication_refusals_write_nothing(tmp_path: Path) -> None:
    flow = screened(tmp_path)
    before = len(flow.store.read("decisions"))
    with pytest.raises(DecisionError, match="no disagreement"):
        adjudicate(flow.store, FILTER, "p1", "include", "I1", "agree", by=HUMAN)
    with pytest.raises(DecisionError):
        adjudicate(flow.store, FILTER, "p2", "include", "I1", "x", by="filter-agent")
    with pytest.raises(DecisionError, match="criterion"):
        adjudicate(flow.store, FILTER, "p2", "include", "Z9", "x", by=HUMAN)
    with pytest.raises(TransitionError, match="filter.fulltext"):
        adjudicate(flow.store, "filter.fulltext", "p2", "include", "I1", "x", by=HUMAN)
    assert len(flow.store.read("decisions")) == before


def test_approval_is_refused_with_the_counts(tmp_path: Path) -> None:
    flow = project(tmp_path)
    assert APPROVAL_CHECKS[FILTER] and blocking_reason(flow.store, FILTER, HUMAN) is not None
    agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})
    person_screens(flow, {"p1": "include", "p2": "exclude"})
    reason = blocking_reason(flow.store, FILTER, HUMAN)
    assert reason == (
        "filter cannot be approved: 4 papers have no blind decision (p3, p4, p5, p6); "
        "1 disagreements are unsettled (p2)"
    )
    person_screens(flow, {p: h for p, (_, h) in FIXTURE.items() if p not in ("p1", "p2")})
    assert blocking_reason(flow.store, FILTER, HUMAN) == (
        "filter cannot be approved: 3 disagreements are unsettled (p2, p4, p5)"
    )
    flow.start_drafting(FILTER, by=HUMAN)
    for paper in ("p2", "p4", "p5"):
        adjudicate(flow.store, FILTER, paper, "include", "I1", "settled", by=SECOND)
    assert dual_ready(flow.store, FILTER) is None


def test_one_click_confirmation_is_unavailable_in_a_systematic_review(tmp_path: Path) -> None:
    flow = project(tmp_path)
    agent_screens(flow, {"p1": "include"})
    with pytest.raises(DecisionError, match="screens blind"):
        flow.confirm(["p1"], by=HUMAN)
    with pytest.raises(DecisionError, match="screens blind"):
        flow.confirm(None, by=HUMAN)
    assert [d.by for d in flow.store.read("decisions")] == [FILTER_AGENT]


def test_a_scoping_project_is_unchanged(tmp_path: Path) -> None:
    flow = project(tmp_path, review_type="scoping", slug="scope")
    agent_screens(flow, {"p1": "include", "p2": "exclude"})
    assert hidden_verdicts(flow.store, FILTER) == set()  # the verdicts show at once
    records, _ = flow.confirm(["p1"], by=HUMAN)  # one-click confirmation still works
    assert records[0].blind is False and records[0].role == "screen"
    person_screens(flow, {"p2": "include"})  # an overturn after seeing the verdict
    assert flow.store.read("decisions")[-1].blind is False
    assert not [e for e in flow.store.read("events") if e.kind == REVEALED]
    assert dual_ready(flow.store, FILTER) is None
    assert blocking_reason(flow.store, FILTER, HUMAN) is None
    person_screens(flow, {"p3": "exclude"})  # only a two-reviewer review marks blind
    assert flow.store.read("decisions")[-1].blind is False


def test_after_a_criteria_change_the_person_decides_blind_again(tmp_path: Path) -> None:
    from literate.core.protocol import Criterion, protocol_to_yaml
    from tests.stages.test_filter import PROTOCOL

    flow = screened(tmp_path)
    new = PROTOCOL.model_copy(
        update={"inclusion": (Criterion(id="I1", text="Evaluates a large model"),)}
    )
    flow.store.write_version("protocol", protocol_to_yaml(new))
    flow.store.update_meta(protocol_version=2)  # as an amendment adopts it
    report = phase_report(flow.store, FILTER)
    assert report.pairs == 0 and len(report.without_blind) == len(FIXTURE)
    agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})  # screened again under v2
    assert hidden_verdicts(flow.store, FILTER) == set(FIXTURE)
    person_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})  # agrees, blind, this time
    assert all(d.blind for d in flow.store.read("decisions")[-len(FIXTURE) :])
    revealed = [e for e in flow.store.read("events") if e.kind == REVEALED]
    assert {e.data["protocol_version"] for e in revealed} == {1, 2}
    assert dual_ready(flow.store, FILTER) is None


def _send_back(flow: ProjectFlow) -> None:
    flow.start_drafting(FILTER, by=HUMAN)
    flow.submit(FILTER, by=HUMAN)
    flow.send_back(FILTER, "you were wrong on p2 and p4", by=HUMAN)


def test_a_send_back_rescreen_does_not_change_the_comparison(tmp_path: Path) -> None:
    flow = screened(tmp_path)
    before = phase_report(flow.store, FILTER)
    _send_back(flow)
    agent_screens(flow, {p: h for p, (_, h) in FIXTURE.items()}, tag=" after the note")
    assert phase_report(flow.store, FILTER) == before


def test_a_paper_decided_after_a_send_back_voided_its_unseen_verdict_is_blind(
    tmp_path: Path,
) -> None:
    flow = project(tmp_path)
    agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})  # all hidden, none decided
    _send_back(flow)
    person_screens(flow, {"p1": "include"})  # before the re-run reaches p1
    assert flow.store.read("decisions")[-1].blind is True
    assert not [e for e in flow.store.read("events") if e.kind == REVEALED]
    agent_screens(flow, {"p1": "exclude"}, tag=" re-run")
    person_screens(flow, {p: a for p, (a, _) in FIXTURE.items() if p != "p1"})
    assert all(d.blind for d in flow.store.read("decisions")[-5:])
    assert agent_before_reveal(flow.store)["p1"].decision == "include"  # the first, unseen
    assert dual_ready(flow.store, FILTER) is None


def test_full_text_counts_from_the_shown_decisions_leave_out_hidden_verdicts(
    tmp_path: Path,
) -> None:
    from literate.core.decisions import FULLTEXT, FULLTEXT_AGENT
    from literate.core.dual import shown_final_decisions
    from literate.core.fulltext import fulltext_counts, fulltext_exclusions
    from tests.stages.test_fulltext import to_fulltext

    flow = to_fulltext(tmp_path)
    for paper, value, criterion in (("inc", "include", "I1"), ("uns", "exclude", "E2")):
        flow.store.append(
            "decisions",
            Decision(
                paper_id=paper,
                stage=FULLTEXT,
                decision=value,  # type: ignore[arg-type]
                criterion=criterion,
                reason="agent",
                confidence=0.8,
                by=FULLTEXT_AGENT,
                protocol_version=flow.store.meta.protocol_version,
            ),
        )
    full = fulltext_counts(flow.store)  # the stage's own tally reads every decision
    assert full.included_reports == 1 and full.excluded == {"E2": 1}
    shown = shown_final_decisions(flow.store, FULLTEXT)
    seen = fulltext_counts(flow.store, shown)
    assert seen.included_reports == 0 and seen.excluded == {} and seen.undecided == 3
    assert fulltext_exclusions(flow.store, shown) == []


def test_the_screeners_sentence_says_what_the_agent_learned_from() -> None:
    """#444: the two-reviewer sentence claimed a guide learned from the person's labels even in
    a review where no guide was adopted."""
    from literate.core.dual import screeners_text

    without, with_guide = screeners_text(2), screeners_text(2, guide_adopted=True)
    assert "no screening guide written from the person's labels was adopted" in without
    assert "learns from" not in without
    assert "the agent's screening guide learns from the same person's labels" in with_guide
    assert without.startswith("Screeners") and without.endswith("The counts say what was done.")
    assert screeners_text(1) == screeners_text(1, guide_adopted=True)  # one reviewer: no claim


def test_a_filter_runs_outcome_carries_no_counts_in_a_two_reviewer_review(tmp_path: Path) -> None:
    """#415: the outcome is the job's result, and its counts are the agent's verdicts by
    decision; one reviewer sees them, two do not, on every path a run returns by."""
    from literate.runtime.cost import CostTracker
    from literate.runtime.fake import FakeRuntime
    from literate.stages.filter import _stop, run_filter, shown_counts

    counts = {"include": 2, "exclude": 3, "unsure": 1}
    outcomes = {}
    for kind in ("systematic", "scoping"):
        flow = project(tmp_path / kind, kind, slug=kind)
        agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()})
        assert shown_counts(flow.store, counts) == ({} if kind == "systematic" else counts)
        tracker = CostTracker(flow.store, budget_usd=5.0)
        early = run_filter(flow, FakeRuntime([], tracker), tracker)  # returns before screening
        if flow.machine.status != "drafting":
            flow.start_drafting("filter", by=FILTER_AGENT)
        stopped = _stop(flow, "budget", "budget: none left", 0, 0.0)
        outcomes[kind] = (early.counts, stopped.counts)
        assert early.stop_reason != "completed", early.stop_reason
    assert outcomes["systematic"] == ({}, {})
    assert outcomes["scoping"] == (counts, counts)


def _revealed(flow: ProjectFlow) -> list[tuple[str, str, bool]]:
    return [
        (e.data["paper_id"], e.by, bool(e.data.get("after_blind_decision")))
        for e in flow.store.read("events")
        if e.kind == "screening.revealed"
    ]


def _verdict(flow: ProjectFlow, paper: str, value: str) -> Decision:
    return Decision(
        paper_id=paper,
        stage=FILTER,
        decision=value,  # type: ignore[arg-type]
        criterion="I1",
        reason=f"agent says {value}",
        confidence=0.8,
        by=FILTER_AGENT,
        protocol_version=flow.store.meta.protocol_version,
    )


def test_a_verdict_written_after_the_blind_decision_is_logged_as_shown(tmp_path: Path) -> None:
    """#415: the person decided blind before the agent reached the paper; the verdict shows the
    moment it is written, and that showing is on record, once."""
    from literate.core.dual import record_verdict

    flow = project(tmp_path)
    person_screens(flow, {"p1": "include"})  # no verdict yet: blind, and nothing to reveal
    assert flow.store.read("decisions")[-1].blind and _revealed(flow) == []
    record_verdict(flow.store, _verdict(flow, "p1", "exclude"))
    assert _revealed(flow) == [("p1", FILTER_AGENT, True)]
    assert "p1" not in hidden_verdicts(flow.store, FILTER)  # it does show
    # the comparison is that first verdict, and a second one changes nothing and logs nothing
    record_verdict(flow.store, _verdict(flow, "p1", "include"))
    assert agent_before_reveal(flow.store, FILTER)["p1"].decision == "exclude"
    assert len(_revealed(flow)) == 1
    # a paper nobody decided: hidden, so nothing was shown
    record_verdict(flow.store, _verdict(flow, "p2", "include"))
    assert "p2" in hidden_verdicts(flow.store, FILTER) and len(_revealed(flow)) == 1
    # the person then decides it blind: the usual reveal, by the person
    person_screens(flow, {"p2": "exclude"})
    assert _revealed(flow)[-1] == ("p2", HUMAN, False)


def test_a_rerun_after_a_send_back_voided_an_unseen_verdict_logs_the_showing(
    tmp_path: Path,
) -> None:
    from literate.core.dual import record_verdict

    flow = project(tmp_path)
    agent_screens(flow, {"p1": "include"})
    _send_back(flow)  # the verdict is void, and was never seen
    person_screens(flow, {"p1": "exclude"})
    assert flow.store.read("decisions")[-1].blind and _revealed(flow) == []
    before = phase_report(flow.store, FILTER)
    assert agent_before_reveal(flow.store, FILTER)["p1"].decision == "include"
    assert [d.paper_id for d in before.disagreements] == ["p1"]
    record_verdict(flow.store, _verdict(flow, "p1", "exclude"))  # the re-run agrees with them
    assert _revealed(flow) == [("p1", FILTER_AGENT, True)]
    # the event does not move the comparison: still the agent's own first view, a disagreement
    assert agent_before_reveal(flow.store, FILTER)["p1"].decision == "include"
    assert phase_report(flow.store, FILTER) == before
    # and the person's next decision on it is not blind: the verdict has been shown
    person_screens(flow, {"p1": "include"})
    assert flow.store.read("decisions")[-1].blind is False


def test_one_reviewer_logs_no_showing_for_a_verdict(tmp_path: Path) -> None:
    from literate.core.dual import record_verdict

    flow = project(tmp_path, "scoping", slug="scoping")
    person_screens(flow, {"p1": "include"})
    record_verdict(flow.store, _verdict(flow, "p1", "exclude"))
    assert _revealed(flow) == [] and flow.store.read("decisions")[-1].by == FILTER_AGENT


def test_the_filter_stage_logs_the_showing_of_a_verdict_it_writes(tmp_path: Path) -> None:
    """The stage itself writes through ``record_verdict``, for a verdict and for a hand-over."""
    from literate.runtime.cost import CostTracker
    from literate.runtime.fake import FakeRuntime, FakeTurn
    from literate.stages.filter import _hand_over, screen_paper
    from tests.stages.test_filter import _output

    flow = project(tmp_path)
    person_screens(flow, {"p1": "include", "p2": "include"})
    flow.start_drafting(FILTER, by=FILTER_AGENT)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome = screen_paper(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker, "p1")
    assert outcome.ok and _revealed(flow) == [("p1", FILTER_AGENT, True)]
    _hand_over(
        flow.store, "p2", "HTTP 500", None
    )  # the agent's unsure on a paper it could not screen
    assert _revealed(flow)[-1] == ("p2", FILTER_AGENT, True)


def test_a_verdict_on_an_undecided_paper_reads_the_decisions_once_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#822, #847: the common case in a run (no person has decided the paper) reads only the
    decisions appended since the last verdict, and none of the events or protocol versions, nor
    the whole decisions log; a paper decided blind still logs."""
    from literate.core.dual import record_verdict

    flow = project(tmp_path)
    person_screens(flow, {"p1": "include"})
    store = flow.store
    real_read, real_version = store.read, store.read_version
    reads: list[str] = []

    def counted(log: str) -> Any:
        reads.append(log)
        return real_read(log)  # type: ignore[call-overload]

    def counted_version(kind: str, number: int) -> str:
        reads.append(f"version:{kind}")
        return real_version(kind, number)  # type: ignore[arg-type]

    real_since = store.read_decisions_since
    new: list[int] = []

    def counted_since(after: int) -> Any:
        cursor, records = real_since(after)
        new.append(len(records))
        reads.append("since")
        return cursor, records

    monkeypatch.setattr(store, "read", counted)
    monkeypatch.setattr(store, "read_version", counted_version)
    monkeypatch.setattr(store, "read_decisions_since", counted_since)
    record_verdict(store, _verdict(flow, "p2", "include"))
    record_verdict(store, _verdict(flow, "p3", "include"))
    assert reads == ["since", "since"]  # never the whole log
    assert new[1] == 1  # the second verdict read only the one decision appended since the first
    reads.clear()
    record_verdict(store, _verdict(flow, "p1", "exclude"))  # decided blind: the full check
    assert "events" in reads
    monkeypatch.undo()
    assert _revealed(flow) == [("p1", FILTER_AGENT, True)]


def test_a_verdict_after_a_criteria_change_reveals_nothing_decided_under_the_old_ones(
    tmp_path: Path,
) -> None:
    """#822: the person decided p1 blind under v1; changed criteria are adopted as v2, so that
    decision no longer counts, and the agent's new verdict on p1 is no showing after a blind
    decision under the criteria in force."""
    from literate.core.dual import record_verdict
    from literate.core.protocol import Criterion, protocol_to_yaml
    from tests.stages.test_filter import PROTOCOL

    flow = project(tmp_path)
    person_screens(flow, {"p1": "include"})
    assert flow.store.read("decisions")[-1].blind
    new = PROTOCOL.model_copy(
        update={"inclusion": (Criterion(id="I1", text="Evaluates a large model"),)}
    )
    flow.store.write_version("protocol", protocol_to_yaml(new))
    flow.store.update_meta(protocol_version=2)  # as an amendment adopts it
    record_verdict(flow.store, _verdict(flow, "p1", "exclude"))
    assert _revealed(flow) == []


def test_a_blind_decision_made_during_a_run_is_seen_by_the_next_verdict(tmp_path: Path) -> None:
    """#847: the blind screens are kept per store but read again from the cursor each time, so a
    person's blind decision recorded between two verdicts is never missed."""
    from literate.core.dual import record_verdict

    flow = project(tmp_path)
    record_verdict(flow.store, _verdict(flow, "p1", "include"))  # the cache is read here
    person_screens(flow, {"p2": "exclude"})  # the person decides p2 blind meanwhile
    record_verdict(flow.store, _verdict(flow, "p2", "include"))
    assert _revealed(flow) == [("p2", FILTER_AGENT, True)]
