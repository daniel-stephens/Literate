"""The synthesis plan and certainty (issues #412 and #411, H8-6a, from #386): a plan approved by
a person before synthesis in a systematic review and stated in the report's methods; certainty
per outcome with every domain rated with a reason, levels computed in code, overrides with a
reason and the report's summary of findings; and a scoping project left exactly as it was."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from literate.api.jobs import CERTAINTY_RUN
from literate.core import certainty as cert
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.gates import blocking_reason
from literate.core.jobs import JobEnv, run_job
from literate.core.machine import TransitionError
from literate.core.models import Appraisal, Decision, Study
from literate.core.protocol import Outcome, protocol_to_yaml
from literate.core.synthesis_plan import (
    PlanError,
    SynthesisPlan,
    adopted_protocol,
    approve_plan,
    approved_plan,
    read_plan,
    require_plan,
    write_plan,
)
from literate.export.methods import methods
from literate.runtime.base import check_submission
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.base import AGENT_RUN
from literate.stages.synthesis import run_synthesis
from literate.stages.synthesis_plan import (
    override_certainty,
    plan_schema,
    run_certainty,
    run_plan,
)
from tests.core.test_synthesis import _output
from tests.stages.test_review import HUMAN, PAPERS, PROTOCOL
from tests.stages.test_synthesis import to_synthesis

OUTCOMES = (Outcome(id="O1", name="Defects"), Outcome(id="O2", name="Effort"))
DESIGNS = {"p-long": "randomized controlled experiment", "p-two": "case study"}


def _plan(**changes: Any) -> dict[str, Any]:
    group = {
        "id": "G1",
        "name": "Pair programming",
        "rationale": "Same intervention.",
        "outcome_ids": ["O1", "O2"],
        "metric": "Defects per KLOC; hours.",
        "method": "vote_counting_direction_of_effect",
        "method_reason": "effects are reported in different units",
    }
    return {
        "groups": [group],
        "heterogeneity": "By team experience.",
        "sensitivity": "Without studies at serious risk of bias.",
        "reporting_bias": "Missing outcomes noted per study.",
        **changes,
    }


def _domain(rating: str = "no_serious", ids: list[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"rating": rating, "reason": "p-long and p-two agree."}
    if ids is not None:
        out["appraisal_ids"] = ids
    return out


def _rows(rob: dict[str, Any], **domains: dict[str, Any]) -> dict[str, Any]:
    def row(oid: str) -> dict[str, Any]:
        rated = {d: domains.get(d, _domain()) for d in cert.DOMAINS}
        rated["risk_of_bias"] = rob
        return {
            "outcome_id": oid,
            "finding": "Fewer defects.",
            "study_ids": ["p-long", "p-two"],
            "domains": rated,
        }

    return {"rows": [row("O1"), row("O2")]}


def at_synthesis(
    tmp_path: Path, *, outcomes: bool = True, appraised: bool = True, until: str = "synthesis"
) -> ProjectFlow:
    """A systematic review at ``until``: p-long (randomized) and p-two (case study) included at
    both screening phases, with the protocol's outcomes when ``outcomes``, each study appraised
    and confirmed by a person when ``appraised``."""
    flow = ProjectFlow.create(tmp_path, "sys", "Systematic demo", "systematic")
    store = flow.store
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    protocol = PROTOCOL.model_copy(update={"outcomes": OUTCOMES if outcomes else ()})
    store.write_version("protocol", protocol_to_yaml(protocol))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    for paper in (PAPERS[0], PAPERS[3]):
        store.write_paper(paper)
        for stage in ("filter", "filter.fulltext"):
            store.append(
                "decisions",
                Decision(
                    paper_id=paper.id,
                    stage=stage,
                    decision="include",
                    criterion="I1",
                    reason="fits",
                    confidence=1.0,
                    by=HUMAN,
                    protocol_version=1,
                ),
            )
        sid = paper.id
        store.append(
            "studies",
            Study(
                study_id=sid,
                report_ids=[sid],
                primary_report=sid,
                design=DESIGNS[sid],
                design_reason="stated",
                by="appraisal-agent",
            ),
        )
        if appraised:
            fields = {
                "study_id": sid,
                "paper_id": sid,
                "tool": "se-quality-2008",
                "tool_version": "2008",
                "item_id": "1",
                "judgement": "no",
                "reason": "not reported",
            }
            agent = Appraisal(id=f"run-{sid}:1", by="appraisal-agent", **fields)
            store.append("appraisals", agent)
            store.append(
                "appraisals", Appraisal(id=f"ok-{sid}", by=HUMAN, confirms=agent.id, **fields)
            )
    return advance(flow, until)


def advance(flow: ProjectFlow, until: str) -> ProjectFlow:
    """Move ``flow`` on through the machine (no agent, no gates) until it is at ``until``."""
    machine = flow.machine
    while machine.current_checkpoint != until:
        checkpoint = machine.current_checkpoint
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    return flow


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return at_synthesis(tmp_path)


def _agent(flow: ProjectFlow, run: Any, *turns: FakeTurn) -> tuple[Any, FakeRuntime]:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(list(turns), tracker, model="fake-1")
    return run(flow.store, runtime, tracker), runtime


def _approved(flow: ProjectFlow) -> None:
    write_plan(flow.store, SynthesisPlan.model_validate(_plan()), by=HUMAN)
    approve_plan(flow.store, 1, by=HUMAN)


def test_a_scoping_project_is_byte_for_byte_unchanged(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "synth", "Synthesis demo", "scoping")
    to_synthesis(flow)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="fake-1")
    assert run_synthesis(flow, runtime, tracker).ok  # no plan needed
    text = flow.store.read_version("report", 1)
    # the quote and claim checks (H13-10) are the one section added since; the rest is unchanged
    start, end = text.index("\n## Quote and claim checks"), text.index("\n## Evidence")
    assert "4 checked; 4 found word for word" in text[start:end]
    report = (text[:start] + text[end:]).encode()
    message = runtime.tasks[0].messages[0].content.encode()
    # hashes of the report from the code before H8-6, and of the agent's message since #712 (the
    # tally lines of the yes/no and category questions are the one change to it)
    assert hashlib.sha256(report).hexdigest() == (
        "1baba5b27f52359205492b947c57a8e4848863fcc3abc9fc6c82eac23f2e3cd6"
    )
    assert hashlib.sha256(message).hexdigest() == (
        "eb8d9f1162605913a0cc2ae77752121df676e6a1f83fef6d9730a923e8ff6b8d"
    )
    assert blocking_reason(flow.store, "synthesis", HUMAN) is None
    with pytest.raises(TransitionError, match="no synthesis plan"):
        _agent(flow, run_plan)


def test_synthesis_waits_for_a_person_to_approve_a_plan(flow: ProjectFlow) -> None:
    with pytest.raises(TransitionError, match="approve a synthesis plan"):
        tracker = CostTracker(flow.store, budget_usd=5.0)
        run_synthesis(flow, FakeRuntime([], tracker), tracker)
    outcome, runtime = _agent(flow, run_plan, FakeTurn.final(_plan()))
    assert outcome.ok and outcome.version == 1
    assert "Study p-long: design randomized controlled experiment" in (
        runtime.tasks[0].messages[0].content
    )
    assert approved_plan(flow.store) is None
    with pytest.raises(DecisionError):
        approve_plan(flow.store, 1, by="synthesis-plan-agent")
    approved = approve_plan(flow.store, 1, by=HUMAN)
    assert approved.after_extraction and approved.by == HUMAN
    assert "Approved: version [1](../events.jsonl" in methods(flow.store)[0]  # not yet followed
    assert "outcome_ids" in flow.store.read_version("synthesis_plan", 1)


def test_the_plan_proposes_outcomes_only_when_the_protocol_has_none(tmp_path: Path) -> None:
    flow = at_synthesis(tmp_path, outcomes=False)
    with pytest.raises(PlanError, match="proposes them"):
        write_plan(flow.store, SynthesisPlan.model_validate(_plan()), by=HUMAN)
    proposed = [{"id": "O1", "name": "Defects"}, {"id": "O2", "name": "Effort"}]
    outcome, _ = _agent(flow, run_plan, FakeTurn.final(_plan(outcomes=proposed)))
    assert outcome.ok and [o.id for o in read_plan(flow.store, 1).outcomes] == ["O1", "O2"]
    flow2 = at_synthesis(tmp_path / "b")
    with pytest.raises(PlanError, match="must not propose"):
        write_plan(flow2.store, SynthesisPlan.model_validate(_plan(outcomes=proposed)), by=HUMAN)
    unknown = _plan(groups=[{**_plan()["groups"][0], "outcome_ids": ["O1"]}])
    with pytest.raises(PlanError, match=r"in no group: \['O2'\]"):
        write_plan(flow2.store, SynthesisPlan.model_validate(unknown), by=HUMAN)


def test_the_report_states_the_approved_plan_and_approval_waits_for_it(
    flow: ProjectFlow,
) -> None:
    assert blocking_reason(flow.store, "synthesis", HUMAN) == "no synthesis plan is approved"
    _approved(flow)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="fake-1")
    assert run_synthesis(flow, runtime, tracker).ok
    first = runtime.tasks[0].messages[0].content
    assert "Follow the approved synthesis plan:\n<plan>\n### Synthesis methods" in first
    report = flow.store.read_version("report", 1)
    stated = report.split("### Synthesis methods\n\n", 1)[1].split("\n", 1)[0]
    assert stated.startswith(
        f"Results were synthesised without meta-analysis, following synthesis plan v1, approved "
        f"by {HUMAN} on "
    )
    assert "It was approved after data extraction. Groups: G1 (Pair programming" in stated
    assert "vote counting based on direction of effect, because effects are" in stated
    assert "Sensitivity: Without studies at serious risk of bias." in stated
    assert report.index("### Synthesis methods") < report.index("## Overview")
    assert "Synthesis followed the approved version [1](../events.jsonl" in methods(flow.store)[0]
    assert ", after data extraction." in methods(flow.store)[0]
    assert blocking_reason(flow.store, "synthesis", HUMAN) == (
        "certainty is not rated under synthesis plan v1"
    )
    write_plan(flow.store, SynthesisPlan.model_validate(_plan(sensitivity="None.")), by=HUMAN)
    with pytest.raises(TransitionError, match="send it back before"):
        approve_plan(flow.store, 2, by=HUMAN)  # the report under review followed v1
    flow.send_back("synthesis", "use v2", by=HUMAN)
    approve_plan(flow.store, 2, by=HUMAN)
    assert blocking_reason(flow.store, "synthesis", HUMAN) == (
        "report v1 follows synthesis plan v1, but v2 is approved; run synthesis again"
    )
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="fake-1")
    assert run_synthesis(flow, runtime, tracker).ok
    assert "following synthesis plan v2," in flow.store.read_version("report", 2)
    assert blocking_reason(flow.store, "synthesis", HUMAN) == (
        "certainty is not rated under synthesis plan v2"
    )


def test_a_plan_approved_before_extraction_says_nothing_of_it(tmp_path: Path) -> None:
    flow = at_synthesis(tmp_path, until="review")
    _approved(flow)
    assert approved_plan(flow.store).after_extraction is False  # type: ignore[union-attr]
    advance(flow, "synthesis")
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="fake-1")
    assert run_synthesis(flow, runtime, tracker).ok
    report = flow.store.read_version("report", 1)
    assert "### Synthesis methods" in report and "after data extraction" not in report
    text, numbers = methods(flow.store)
    assert f"by `{HUMAN}` on " in text and ", after data extraction" not in text
    assert numbers["synthesis_plan.approved"] == "1"


def test_an_amendment_that_drops_an_outcome_needs_a_new_plan(flow: ProjectFlow) -> None:
    _approved(flow)
    _amend_away_o2(flow.store)
    with pytest.raises(TransitionError, match="no longer fits protocol v2"):
        require_plan(flow.store)
    assert "unknown outcomes: ['O2']" in (blocking_reason(flow.store, "synthesis", HUMAN) or "")


def _amend_away_o2(store: Any) -> None:
    """Amend the protocol to drop outcome O2, so a plan approved before no longer fits it."""
    protocol = PROTOCOL.model_copy(update={"outcomes": OUTCOMES[:1]})
    store.write_version("protocol", protocol_to_yaml(protocol))
    store.update_meta(protocol_version=2)


def test_certainty_is_refused_under_a_plan_that_no_longer_fits(flow: ProjectFlow) -> None:
    """The agent's rating, the job that runs it and a person's override all refuse a plan the
    web marks "to draft again", with its reason, and write nothing (#1033)."""
    _approved(flow)
    rated = _rows(_domain("serious", ["ok-p-long"]))
    assert _agent(flow, run_certainty, FakeTurn.final(rated))[0].ok
    _amend_away_o2(flow.store)
    stale = "synthesis plan v1 no longer fits protocol v2"
    events = len(flow.store.read("events"))
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(rated)], tracker, model="fake-1")
    with pytest.raises(TransitionError, match=stale):
        run_certainty(flow.store, runtime, tracker)
    assert runtime.tasks == []  # no agent was asked
    # the job, queued before the amendment, fails with the same reason
    with pytest.raises(TransitionError, match=stale):
        run_job(
            CERTAINTY_RUN,
            JobEnv(flow.store, lambda store, name, model, **_: (tracker, runtime, model)),
            {"request": "", "runtime": "fake", "model": None},
        )
    assert runtime.tasks == []
    with pytest.raises(TransitionError, match=stale):
        override_certainty(flow.store, "O1", "low", "small samples", by=HUMAN)
    assert cert.latest(flow.store)[0] == 1  # type: ignore[index]
    assert len(flow.store.read("events")) == events
    # a new plan approved, but certainty not rated under it yet: no override of the old rating
    write_plan(
        flow.store,
        SynthesisPlan.model_validate(
            _plan(groups=[{**_plan()["groups"][0], "outcome_ids": ["O1"]}])
        ),
        by=HUMAN,
    )
    approve_plan(flow.store, 2, by=HUMAN)
    with pytest.raises(TransitionError, match="certainty is not rated under synthesis plan v2"):
        override_certainty(flow.store, "O2", "low", "small samples", by=HUMAN)
    assert cert.latest(flow.store)[0] == 1  # type: ignore[index]


@pytest.mark.parametrize(
    ("turn", "stop_reason", "reason"),
    [
        (FakeTurn.failure("HTTP 500"), "error", "error: HTTP 500"),
        (
            FakeTurn.final(_plan(groups=[{**_plan()["groups"][0], "outcome_ids": ["O1"]}])),
            "completed",
            "invalid_output: outcomes in no group: ['O2']",
        ),
    ],
)
def test_a_failed_plan_run_writes_only_its_reason(
    flow: ProjectFlow, turn: FakeTurn, stop_reason: str, reason: str
) -> None:
    outcome, _ = _agent(flow, run_plan, turn)
    assert not outcome.ok and outcome.stop_reason == stop_reason
    assert outcome.reason is not None and outcome.reason.startswith(reason)
    (failed,) = [e for e in flow.store.read("events") if e.kind == "synthesis_plan.failed"]
    assert failed.data["reason"] == outcome.reason
    assert flow.store.list_versions("synthesis_plan") == []


@pytest.mark.parametrize(
    ("designs", "start"),
    [
        ({"a": "Randomised controlled trial", "b": "RCT"}, "high"),
        ({"a": "randomized experiment", "b": "quasi-randomized experiment"}, "low"),
        ({"a": "observational, not randomized"}, "low"),
        ({"a": "non-RCT comparison"}, "low"),
        ({"a": "pseudo-randomized experiment"}, "low"),
        ({"a": "randomized experiment; randomization unclear"}, "low"),
        ({"a": "randomized"}, "low"),  # no design word: not counted
        # #420: a negation about something else does not undo the randomization
        ({"a": "RCT, no blinding"}, "high"),
        ({"a": "randomized controlled trial without a placebo arm"}, "high"),
        ({"a": "No blinding; randomised controlled trial"}, "high"),
        ({"a": "Randomized experiment (not double-blind)"}, "high"),
        # one just before the phrase, or about the randomization itself, still does
        ({"a": "cohort study, not a truly randomized trial"}, "low"),
        ({"a": "unclear whether randomised trial"}, "low"),
        ({"a": "controlled trial with no randomization, called an RCT"}, "low"),
        ({"a": "a trial without randomization (not an RCT)"}, "low"),
        # a negated "randomized" beside a randomization phrase, or further before it
        ({"a": "randomized controlled trial (quasi-randomised)"}, "low"),
        ({"a": "RCT, participants not randomized"}, "low"),
        ({"a": "controlled trial, not randomized; compared with an earlier RCT"}, "low"),
        ({"a": "non-randomized comparison within an RCT"}, "low"),
        ({"a": "cohort study, not a double-blind randomized trial"}, "low"),
        ({"a": "not a prospective double-blind randomized controlled trial"}, "low"),
        ({"a": "unrandomised controlled trial, later reported as an RCT"}, "low"),
        # "random", "randomly", "no RCT" and quasi-experiments
        ({"a": "RCT; participants were not randomly assigned"}, "low"),
        ({"a": "RCT (quasi-random allocation)"}, "low"),
        ({"a": "randomized controlled trial with non-random allocation"}, "low"),
        ({"a": "randomized controlled trial, allocation not random"}, "low"),
        ({"a": "cohort study, no RCT"}, "low"),
        ({"a": "controlled trial without an RCT design"}, "low"),
        ({"a": "quasi-experimental study, compared with an earlier RCT"}, "low"),
        ({"a": "quasi-experimental study compared with an RCT"}, "low"),
        # the randomization doubted a word or two after it is named
        ({"a": "RCT; randomization procedure unclear"}, "low"),
        ({"a": "RCT, method of randomization unclear"}, "low"),
        ({"a": "RCT, randomization was not reported"}, "low"),
        ({"a": "RCT without blinding"}, "high"),
        ({"a": "RCT, no placebo and no blinding of assessors"}, "high"),
        ({"a": "cohort study (RCT not feasible)"}, "low"),
        ({"a": "randomized controlled trial not conducted"}, "low"),
        ({"a": "no blinding or randomization, compared with an RCT"}, "low"),
        ({"a": "RCT; nonrandom allocation"}, "low"),
        ({"a": "nonrandomized comparison within an RCT"}, "low"),
        # negations that go with another word
        ({"a": "non-inferiority randomized controlled trial"}, "high"),
        ({"a": "non-blinded randomized trial"}, "high"),
        ({"a": "RCT with block randomization and no blinding"}, "high"),
        ({"a": "case study"}, "low"),
        ({"a": None}, "low"),
    ],
)
def test_the_starting_level_comes_from_study_design(
    designs: dict[str, str | None], start: str
) -> None:
    level, reason = cert.starting_level(designs)
    assert level == start
    assert ("no design recorded for a" in reason) == (designs == {"a": None})


@pytest.mark.parametrize(
    ("start", "ratings", "expected"),
    [
        ("high", [], "high"),
        ("high", ["serious"], "moderate"),
        ("high", ["serious", "very_serious"], "very_low"),
        ("low", ["very_serious", "serious"], "very_low"),  # never below very low
        ("low", ["not_assessed"], "low"),
    ],
)
def test_the_default_is_computed_from_start_and_domains(
    start: cert.Level, ratings: list[str], expected: str
) -> None:
    domains = dict.fromkeys(cert.DOMAINS, cert.DomainRating(rating="no_serious", reason="ok"))
    for name, rating in zip(cert.DOMAINS, ratings, strict=False):
        ids = ("x",) if name == "risk_of_bias" and rating != "not_assessed" else ()
        domains[name] = cert.DomainRating(rating=rating, reason="r", appraisal_ids=ids)  # type: ignore[arg-type]
    assert cert.default_level(start, domains) == expected  # type: ignore[arg-type]


def test_a_risk_of_bias_downgrade_without_a_record_gets_a_correction_turn(
    flow: ProjectFlow,
) -> None:
    _approved(flow)
    bad = _rows(_domain("serious"))
    good = _rows(_domain("serious", ["ok-p-long"]), consistency=_domain("very_serious"))
    outcome, runtime = _agent(flow, run_certainty, FakeTurn.final(bad), FakeTurn.final(good))
    assert outcome.ok and outcome.version == 1
    assert len(runtime.tasks) == 1
    assert "Appraisal A1 (study S1, item 1): no" in runtime.tasks[0].messages[0].content
    (run,) = [e for e in flow.store.read("events") if e.kind == AGENT_RUN]
    assert run.data["turns"] == 2  # the rules refused the first output: a correction turn
    version, doc = cert.latest(flow.store)  # type: ignore[misc]
    row = doc.rows[0]
    assert (row.start, row.default) == ("low", "very_low")  # p-two is not randomized
    assert row.domains["risk_of_bias"].appraisal_ids == ("ok-p-long",)
    with pytest.raises(ValueError, match="cites appraisals"):
        cert.CertaintyRow.model_validate(
            {
                **row.model_dump(),
                "domains": {**row.model_dump()["domains"], "risk_of_bias": _domain("serious")},
            }
        )


def test_without_appraisal_records_risk_of_bias_is_not_assessed(tmp_path: Path) -> None:
    flow = at_synthesis(tmp_path, appraised=False)
    _approved(flow)
    assert cert.output_rules(["O1"], ["p-long"], {})["properties"]["rows"]["items"]["properties"][
        "domains"
    ]["properties"]["risk_of_bias"] == {"properties": {"rating": {"const": "not_assessed"}}}
    with pytest.raises(cert.CertaintyError, match="not_assessed"):
        cert.certainty_from_output(
            _rows(_domain("serious", ["x"])), flow.store, 1, ["O1", "O2"], {}
        )
    outcome, _ = _agent(flow, run_certainty, FakeTurn.final(_rows(_domain("not_assessed"))))
    assert outcome.ok
    assert cert.latest(flow.store)[1].rows[0].domains["risk_of_bias"].rating == "not_assessed"  # type: ignore[index]


def test_summary_of_findings_override_and_gate(flow: ProjectFlow) -> None:
    _approved(flow)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="fake-1")
    assert run_synthesis(flow, runtime, tracker).ok
    assert "Follow the approved synthesis plan" in runtime.tasks[0].messages[0].content
    report = flow.store.read_version("report", 1)
    assert "### Synthesis methods" in report and "vote counting based on direction" in report
    assert "Certainty is not yet rated." in report
    assert blocking_reason(flow.store, "synthesis", HUMAN) == (
        "certainty is not rated under synthesis plan v1"
    )
    outcome, _ = _agent(
        flow, run_certainty, FakeTurn.final(_rows(_domain("serious", ["ok-p-two"])))
    )
    assert outcome.ok
    report = flow.store.read_version("report", 2)  # re-rendered from certainty v1
    assert "Ratings from certainty v1, under synthesis plan v1." in report
    assert (
        "| O1. Defects | Fewer defects. | 2 | Low (1 of 2 studies are not randomized) |" in report
    )
    assert "| Very low |" in report
    written = [e for e in flow.store.read("events") if e.kind == "certainty.written"]
    assert written[0].data == {"version": 1, "overrides_kept": [], "report_version": 2}
    with pytest.raises(DecisionError):
        override_certainty(flow.store, "O1", "moderate", "two large experiments", by="agent")
    with pytest.raises(cert.CertaintyError):
        override_certainty(flow.store, "O9", "moderate", "why", by=HUMAN)
    assert override_certainty(flow.store, "O1", "moderate", "two large experiments", by=HUMAN) == 2
    row = cert.latest(flow.store)[1].rows[0]  # type: ignore[index]
    assert row.level == "moderate" and row.override.by == HUMAN  # type: ignore[union-attr]
    assert row.override.reason == "two large experiments"  # type: ignore[union-attr]
    events = [e for e in flow.store.read("events") if e.kind == "certainty.overridden"]
    assert events[0].by == HUMAN and events[0].data["reason"] == "two large experiments"
    assert events[0].data["report_version"] == 3
    report = flow.store.read_version("report", 3)
    assert f"Moderate (set by {HUMAN}: two large experiments)" in report
    assert report.count("## Summary of findings") == 1 and report.count("## Evidence") == 1
    # the rewrite keeps the quote and claim checks that follow the summary (H13-10)
    assert report.count("## Quote and claim checks") == 1
    assert report.index("## Summary of findings") < report.index("## Quote and claim checks")
    # a new rating keeps the person's override; clearing it goes back to the default
    rerun = _rows(_domain("serious", ["ok-p-two"]))
    assert _agent(flow, run_certainty, FakeTurn.final(rerun))[0].version == 3
    assert cert.latest(flow.store)[1].rows[0].level == "moderate"  # type: ignore[index]
    written = [e for e in flow.store.read("events") if e.kind == "certainty.written"]
    assert written[-1].data["overrides_kept"] == ["O1"]
    assert override_certainty(flow.store, "O1", None, "the default is right", by=HUMAN) == 4
    assert cert.latest(flow.store)[1].rows[0].level == "very_low"  # type: ignore[index]
    assert blocking_reason(flow.store, "synthesis", HUMAN) is None
    flow.approve("synthesis", by=HUMAN)
    with pytest.raises(TransitionError):
        override_certainty(flow.store, "O1", "low", "why", by=HUMAN)
    with pytest.raises(TransitionError, match="can no longer change"):
        approve_plan(flow.store, 1, by=HUMAN)
    with pytest.raises(TransitionError, match="can no longer change"):
        _agent(flow, run_plan)  # refused before the agent runs: nothing spent
    assert not [e for e in flow.store.read("events") if e.by == "synthesis-plan-agent"]


@pytest.mark.parametrize(
    "bad",
    [
        _rows(_domain("not_assessed")),  # records exist, so risk of bias is rated
        _rows(_domain("serious", ["ok-p-two"]), consistency=_domain("not_assessed")),
        {  # cites p-two's record on a row that lists only p-long
            "rows": [
                {**row, "study_ids": ["p-long"]}
                for row in _rows(_domain("serious", ["ok-p-two"]))["rows"]
            ]
        },
    ],
)
def test_rules_catch_risk_of_bias_mistakes_with_a_correction_turn(
    flow: ProjectFlow, bad: dict[str, Any]
) -> None:
    _approved(flow)
    good = _rows(_domain("serious", ["ok-p-two"]))
    outcome, _ = _agent(flow, run_certainty, FakeTurn.final(bad), FakeTurn.final(good))
    assert outcome.ok
    (run,) = [e for e in flow.store.read("events") if e.kind == AGENT_RUN]
    assert run.data["turns"] == 2


def test_handles_are_shown_with_what_they_stand_for_and_stored_as_real_ids(
    flow: ProjectFlow,
) -> None:
    """H8-14: the agent cites S1/A2, which are stored as the real study and record ids; real ids
    are still accepted."""
    _approved(flow)
    rows = _rows(_domain("serious", ["A2"]))
    for row in rows["rows"]:
        row["study_ids"] = ["S1", "p-two"]
        row["finding"] = "S1 and S2 agree (A2)."
    outcome, runtime = _agent(flow, run_certainty, FakeTurn.final(rows))
    assert outcome.ok
    task = runtime.tasks[0]
    data = task.messages[0].content
    assert "Study S1 (reports p-long): design randomized" in data
    assert "Study S2 (reports p-two): design case study" in data
    assert "Appraisal A2 (study S2, item 1): no: not reported" in data
    assert "- study_ids: S1, S2\n- appraisal_ids: A1, A2" in task.system
    assert "- outcome_id, one row each: O1, O2" in task.system
    row = cert.latest(flow.store)[1].rows[0]  # type: ignore[index]
    assert row.study_ids == ("p-long", "p-two")
    assert row.domains["risk_of_bias"].appraisal_ids == ("ok-p-two",)
    assert row.finding == "p-long and p-two agree (p-two item 1)."
    kept = cert.resolve_handles(
        {"rows": [{"finding": "S1, as in Table S1 and Fig. A2"}]}, {"S1": "p-long", "A2": "x"}
    )
    assert kept["rows"][0]["finding"] == "p-long, as in Table S1 and Fig. A2"


def test_a_wrong_handle_gets_a_correction_listing_the_handles(flow: ProjectFlow) -> None:
    _approved(flow)
    names = cert.handles("S", ["p-long", "p-two"]) | cert.handles("A", ["ok-p-long", "ok-p-two"])
    rules = cert.output_rules(
        ["O1", "O2"], ["p-long", "p-two"], {"ok-p-long": "p-long", "ok-p-two": "p-two"}, names
    )
    bad = _rows(_domain("serious", ["p-9eeb537ebf4b, 6"]))
    problem = check_submission(bad, cert.output_schema(), rules) or ""
    assert "is not allowed: cite appraisal records by one of: A1, A2" in problem
    bad = _rows(_domain("serious", ["A2"]))
    bad["rows"][0]["study_ids"] = ["S1"]
    problem = check_submission(bad, cert.output_schema(), rules) or ""
    assert problem.endswith("cites an appraisal of S2; list S2 in study_ids")
    bad = _rows(_domain("no_serious"))
    bad["rows"][0]["study_ids"] = ["S9"]
    problem = check_submission(bad, cert.output_schema(), rules) or ""
    assert "'S9' is not allowed: cite studies by one of: S1, S2" in problem
    good = _rows(_domain("serious", ["A2"]))
    outcome, _ = _agent(flow, run_certainty, FakeTurn.final(bad), FakeTurn.final(good))
    assert outcome.ok


def test_the_plan_uses_only_the_protocols_outcomes(flow: ProjectFlow) -> None:
    """H8-14: the allowed outcomes are in the prompt, and an invented one is corrected with the
    allowed ids named; uncorrected, the reason is a plain sentence."""
    invented = _plan(groups=[{**_plan()["groups"][0], "outcome_ids": ["O1", "O3"]}])
    seen: list[str] = []

    def script(messages: list[Any]) -> FakeTurn:
        """The invented outcome, then the corrected plan once the rejection has come back."""
        seen.extend(m.tool_result.error or "" for m in messages if m.tool_result is not None)
        return FakeTurn.final(_plan() if seen else invented)

    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(script, tracker, model="fake-1")
    outcome = run_plan(flow.store, runtime, tracker)
    assert outcome.ok
    # the correction the agent was sent on its second turn names the allowed ids (#448)
    (correction,) = [text for text in seen if text]
    assert correction.startswith("rejected: output does not match the schema at groups/0/")
    assert "the protocol's outcomes are O1, O2; use only these" in correction
    assert "Allowed outcome ids: O1 (Defects), O2 (Effort)." in runtime.tasks[0].system
    schema = plan_schema(adopted_protocol(flow.store))
    assert check_submission(invented, schema, None) == (
        "output does not match the schema at groups/0/outcome_ids/1: 'O3' is not allowed: "
        "the protocol's outcomes are O1, O2; use only these"
    )
    outcome, _ = _agent(flow, run_plan, FakeTurn.final(invented))
    assert outcome.reason == (
        "invalid_output: the agent's plan was refused and not corrected: 'O3' is not allowed: "
        "the protocol's outcomes are O1, O2; use only these (at groups/0/outcome_ids/1)"
    )
