"""Full-text screening with the fake runtime (issue #383, H8-3a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.decisions import FULLTEXT, OTHER, UNSCREENED, latest_agent_decisions
from literate.core.flow import ProjectFlow
from literate.core.fulltext import link_reports, record_retrieval
from literate.core.machine import TransitionError
from literate.core.models import Decision, PageText, PaperRecord
from literate.core.protocol import Criterion, Protocol, Question
from literate.runtime.base import ToolCall
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.fulltext import AGENT_ID, SYSTEM_PROMPT, run_fulltext, screen_report
from tests.stages.test_filter import HUMAN, _to_filter

PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(Question(id="Q1", text="Which benchmark?"),),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    exclusion=(Criterion(id="E1", text="Not in English"), Criterion(id="E2", text="No data")),
)
TITLE_ABSTRACT = {"inc": "include", "uns": "unsure", "exc": "exclude", "nopdf": "include"}


def to_fulltext(tmp_path: Path, slug: str = "sys") -> ProjectFlow:
    """A systematic project at ``filter.fulltext``: ``inc`` and ``uns`` have text, ``exc`` was
    excluded at title/abstract, ``nopdf`` has no text."""
    flow = ProjectFlow.create(tmp_path, slug, "Systematic", "systematic")
    papers = tuple(PaperRecord(id=p, title=f"Paper {p}", year=2024) for p in TITLE_ABSTRACT)
    _to_filter(flow, PROTOCOL, start=False, papers=papers)
    for paper in ("inc", "uns", "exc"):
        flow.store.write_pages(paper, [PageText(page=1, text=f"Full text of {paper}.")])
    flow.decide(
        [(p, d, "manual", "title and abstract") for p, d in TITLE_ABSTRACT.items()], by=HUMAN
    )
    machine = flow.machine  # title/abstract screening is not under test
    machine.start_drafting("filter", by=HUMAN)
    machine.submit("filter", by=HUMAN)
    machine.approve("filter", by=HUMAN)
    assert machine.current_checkpoint == FULLTEXT
    return flow


def out(i1: str = "met", e1: str = "not_met", e2: str = "not_met", other: Any = None) -> Any:
    return {
        "checks": [
            {"id": "I1", "verdict": i1, "reason": "Evaluates GPT-4."},
            {"id": "E1", "verdict": e1, "reason": "In English."},
            {"id": "E2", "verdict": e2, "reason": "Reports data."},
        ],
        "reason": "Assessed from the full text.",
        "confidence": 0.8,
        "other_reason": other,
    }


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return to_fulltext(tmp_path)


def _screen(flow: ProjectFlow, runtime: FakeRuntime, tracker: CostTracker, paper: str) -> Any:
    if flow.machine.status != "drafting":
        flow.start_drafting(FULLTEXT, by=AGENT_ID)
    return screen_report(flow, runtime, tracker, paper)


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def test_only_title_abstract_include_or_unsure_with_text_are_screened(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    runtime = FakeRuntime([FakeTurn.final(out())], tracker)
    outcome = run_fulltext(flow, runtime, tracker)
    assert sorted(latest_agent_decisions(flow.store, FULLTEXT)) == ["inc", "uns"]
    assert len(runtime.tasks) == 2 and "Full text of inc." in runtime.tasks[0].messages[0].content
    # nopdf has no text and no retrieval record: it waits for its PDF
    assert not outcome.ok and outcome.stop_reason == "waiting" and outcome.missing == ("nopdf",)
    assert flow.machine.status == "failed"
    record_retrieval(flow.store, "nopdf", "not_retrieved", "paywalled, author did not reply", HUMAN)
    again = run_fulltext(flow, runtime, tracker)
    assert again.ok and again.screened == 0 and flow.machine.status == "awaiting_review"
    assert len(runtime.tasks) == 2  # a not-retrieved report is never assessed


@pytest.mark.parametrize(
    ("verdicts", "criterion", "reason"),
    [
        ({"i1": "not_met"}, "I1", "Assessed from the full text."),
        ({"i1": "not_met", "e2": "met"}, "E2", "Assessed from the full text."),  # not I1 (H8-12)
        ({"e1": "met", "e2": "met"}, "E1", "Assessed from the full text."),
        ({"other": "A retracted paper."}, OTHER, "A retracted paper."),
        ({"e2": "met", "other": "Retracted."}, "E2", "Assessed from the full text."),
    ],
)
def test_an_exclusion_names_exactly_one_reason(
    flow: ProjectFlow,
    tracker: CostTracker,
    verdicts: dict[str, str],
    criterion: str,
    reason: str,
) -> None:
    runtime = FakeRuntime([FakeTurn.final(out(**verdicts))], tracker)
    outcome = _screen(flow, runtime, tracker, "inc")
    assert outcome.ok and outcome.decision == "exclude" and outcome.criterion == criterion
    (decision,) = flow.store.read("decisions")[-1:]
    assert decision.by == AGENT_ID and decision.stage == FULLTEXT
    assert decision.criterion == criterion and decision.reason == reason


def test_a_checklist_missing_a_criterion_gets_a_correction_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    short = out()
    short["checks"] = short["checks"][:2]  # E2 not judged
    runtime = FakeRuntime([FakeTurn.final(short), FakeTurn.final(out(e1="met"))], tracker)
    outcome = _screen(flow, runtime, tracker, "inc")
    assert outcome.ok and outcome.criterion == "E1"
    (run,) = [e for e in flow.store.read("events") if e.kind == "agent.run"]
    assert run.data["turns"] == 2 and run.data["tool_calls"] == 1  # the rejected submission


def test_an_inclusion_id_as_the_exclusion_reason_gets_a_correction_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    cited = {**out(i1="not_met", e2="met"), "excluded_by": "I1"}
    fixed = {**out(i1="not_met", e2="met"), "excluded_by": "E2"}
    runtime = FakeRuntime([FakeTurn.final(cited), FakeTurn.final(fixed)], tracker)
    outcome = _screen(flow, runtime, tracker, "inc")
    assert outcome.ok and outcome.decision == "exclude" and outcome.criterion == "E2"
    (run,) = [e for e in flow.store.read("events") if e.kind == "agent.run"]
    assert run.data["turns"] == 2 and run.data["tool_calls"] == 1  # the rejected submission


def test_the_prompt_says_met_on_an_exclusion_criterion_excludes_the_report(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    system = " ".join(SYSTEM_PROMPT.split())
    assert (
        'An exclusion criterion (E1, E2, ...) describes reports to leave out: "met" means the '
        "exclusion applies and the report is excluded for that reason" in system
    )
    assert 'a study of large language models is "not_met"' in system
    assert "Never give an inclusion id as the exclusion reason." in system
    runtime = FakeRuntime([FakeTurn.final(out())], tracker)
    _screen(flow, runtime, tracker, "inc")
    first = runtime.tasks[0].messages[0].content
    assert '- E1 (exclusion; "met" = this exclusion applies and the paper is excluded): ' in first


def test_a_report_still_invalid_after_correction_becomes_unsure_for_a_person(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    bad = out()
    bad["checks"][0]["id"] = "I9"  # not in the protocol: schema-valid, rule-invalid
    runtime = FakeRuntime([FakeTurn.final(bad)], tracker)
    run_fulltext(flow, runtime, tracker)
    agent = latest_agent_decisions(flow.store, FULLTEXT)
    assert agent["inc"].decision == "unsure" and agent["inc"].criterion == UNSCREENED
    assert len(runtime.tasks) == 4  # each report tried twice


def test_schema_invalid_output_is_handed_over(flow: ProjectFlow, tracker: CostTracker) -> None:
    runtime = FakeRuntime([FakeTurn.final({"checks": []})], tracker)
    run_fulltext(flow, runtime, tracker)
    agent = latest_agent_decisions(flow.store, FULLTEXT)
    assert {agent[p].criterion for p in ("inc", "uns")} == {UNSCREENED}


def test_a_tool_error_is_seen_by_the_agent_and_a_runtime_error_stops_the_run(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    call = ToolCall(id="c1", name="read_paper_pages", arguments={"paper_id": "missing"})
    runtime = FakeRuntime([FakeTurn.calls(call), FakeTurn.final(out())], tracker)
    outcome = _screen(flow, runtime, tracker, "inc")
    assert outcome.ok  # the failed tool call came back as an error; the agent went on
    broken = FakeRuntime([FakeTurn.failure("503 from the API")], tracker)
    stopped = run_fulltext(flow, broken, tracker)
    assert stopped.stop_reason == "unscreened" and "uns" in stopped.missing
    assert "uns" not in latest_agent_decisions(flow.store, FULLTEXT)  # never a fake decision
    assert flow.machine.status == "failed"


def test_an_exceeded_budget_stops_and_fails_the_checkpoint(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=0.0)
    runtime = FakeRuntime([FakeTurn.final(out())], tracker)
    outcome = run_fulltext(flow, runtime, tracker)
    assert outcome.stop_reason == "budget" and flow.machine.status == "failed"
    assert latest_agent_decisions(flow.store, FULLTEXT) == {}


def test_a_send_back_voids_the_agents_decisions_and_reaches_the_prompt(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    record_retrieval(flow.store, "nopdf", "not_retrieved", "not available", HUMAN)
    runtime = FakeRuntime([FakeTurn.final(out())], tracker)
    assert run_fulltext(flow, runtime, tracker).ok
    flow.send_back(FULLTEXT, "E2 means no empirical data at all", by=HUMAN)
    assert latest_agent_decisions(flow.store, FULLTEXT) == {}
    assert run_fulltext(flow, runtime, tracker).screened == 2
    assert "E2 means no empirical data at all" in runtime.tasks[-1].system


def test_screening_is_refused_off_the_checkpoint(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "s", "Scoping", "scoping")
    tracker = CostTracker(flow.store, budget_usd=1.0)
    with pytest.raises(TransitionError):
        run_fulltext(flow, FakeRuntime([], tracker), tracker)


def test_a_runs_counts_are_the_full_text_counts(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#398: the job's counts come from ``fulltext_counts``, as the API's do, in a stopped run
    and a completed one. This project has two reviewers, where a run carries no counts (#415),
    so the review is read as a one-reviewer one for the counts themselves."""
    from literate.core.fulltext import fulltext_counts
    from literate.stages import filter as filter_stage

    assert filter_stage.is_dual(flow.store)
    monkeypatch.setattr(filter_stage, "is_dual", lambda store: False)

    def expected() -> dict[str, int]:
        tally = fulltext_counts(flow.store)
        return {
            "include": tally.included_reports,
            "exclude": sum(tally.excluded.values()),
            "unsure": tally.unsure,
        }

    # two reports of one study: the agent includes the first and excludes the second, which
    # stays included with its study. Counting the decisions alone gave include 1, exclude 1.
    link_reports(flow.store, ["inc", "uns"], primary="inc", by=HUMAN)
    runtime = FakeRuntime([FakeTurn.final(out()), FakeTurn.final(out(e2="met"))], tracker)
    stopped = run_fulltext(flow, runtime, tracker)  # nopdf still waits for its PDF
    linked = {"include": 2, "exclude": 0, "unsure": 0}
    assert stopped.stop_reason == "waiting" and stopped.counts == expected() == linked
    record_retrieval(flow.store, "nopdf", "not_retrieved", "paywalled", HUMAN)
    done = run_fulltext(flow, runtime, tracker)
    assert done.ok and done.counts == expected() == linked


def test_retrieval_state_reads_no_records_when_given_them(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#398: a caller that asks about many reports reads the retrieval records once."""
    from literate.core.fulltext import retrieval_state, retrievals

    record_retrieval(flow.store, "nopdf", "not_retrieved", "paywalled", HUMAN)
    records = retrievals(flow.store)
    reads: list[str] = []
    real_read = type(flow.store).read

    def counting(self: Any, name: str, *args: Any, **kwargs: Any) -> Any:
        reads.append(name)
        return real_read(self, name, *args, **kwargs)

    monkeypatch.setattr(type(flow.store), "read", counting)
    states = {p: retrieval_state(flow.store, p, records) for p in ("inc", "uns", "nopdf")}
    assert states == {"inc": "retrieved", "uns": "retrieved", "nopdf": "not_retrieved"}
    assert "retrievals" not in reads
    assert retrieval_state(flow.store, "nopdf") == "not_retrieved"  # without them, it reads
    assert reads.count("retrievals") == 1


def test_a_two_reviewer_run_carries_no_counts(flow: ProjectFlow, tracker: CostTracker) -> None:
    """#415: the counts are the agent's verdicts by decision; two runs of one paper each would
    give a hidden verdict away. A stopped run and a completed one both leave them out."""
    runtime = FakeRuntime([FakeTurn.final(out()), FakeTurn.final(out(e2="met"))], tracker)
    stopped = run_fulltext(flow, runtime, tracker)  # nopdf still waits for its PDF
    assert stopped.stop_reason == "waiting" and stopped.screened == 2 and stopped.counts == {}
    record_retrieval(flow.store, "nopdf", "not_retrieved", "paywalled", HUMAN)
    done = run_fulltext(flow, runtime, tracker)
    assert done.ok and done.counts == {} and "include" not in done.model_dump()["counts"]


def test_the_full_text_stage_logs_the_showing_of_a_verdict_it_writes(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    """#415: a report the person decided blind before the agent reached it; the agent's verdict
    and its hand-over of a report it could not screen both log the showing."""
    from literate.core.fulltext import decide_fulltext
    from literate.stages.fulltext import _hand_over

    def shown() -> list[tuple[str, str, bool]]:
        return [
            (e.data["paper_id"], e.by, bool(e.data.get("after_blind_decision")))
            for e in flow.store.read("events")
            if e.kind == "screening.revealed" and e.stage == FULLTEXT
        ]

    for paper in ("inc", "uns"):
        assert decide_fulltext(flow.store, paper, "include", "I1", "read in full", HUMAN).blind
    assert shown() == []
    assert _screen(flow, FakeRuntime([FakeTurn.final(out())], tracker), tracker, "inc").ok
    assert shown() == [("inc", AGENT_ID, True)]
    _hand_over(flow.store, "uns", "HTTP 500")
    assert shown()[-1] == ("uns", AGENT_ID, True) and len(shown()) == 2


def test_screening_csv_gives_the_full_text_blind_record_with_an_adjudication(
    flow: ProjectFlow,
) -> None:
    """#415: a disagreement at full text settled by a second person, a verdict still hidden, and
    a report that left full-text screening after it was decided."""
    import csv
    import io

    from literate.core.dual import adjudicate
    from literate.core.fulltext import decide_fulltext
    from literate.export.tables import FULLTEXT_DUAL_COLUMNS, screening_csv

    def cells() -> dict[str, str]:
        rows = csv.DictReader(io.StringIO(screening_csv(flow.store)))
        return {r["id"]: ",".join(r[c] for c in FULLTEXT_DUAL_COLUMNS) for r in rows}

    def agent_says(paper: str, value: str) -> None:
        flow.store.append(
            "decisions",
            Decision(
                paper_id=paper,
                stage=FULLTEXT,
                decision=value,  # type: ignore[arg-type]
                criterion="E1",
                reason=f"agent says {value}",
                confidence=0.8,
                by=AGENT_ID,
                protocol_version=flow.store.meta.protocol_version,
            ),
        )

    agent_says("inc", "exclude")
    agent_says("uns", "exclude")
    assert cells()["inc"] == cells()["uns"] == ",,,,"  # hidden: nothing of the verdicts
    assert decide_fulltext(flow.store, "inc", "include", "I1", "read in full", HUMAN).blind
    assert cells()["inc"] == "include,yes,exclude,,"  # a disagreement, not settled yet
    adjudicate(flow.store, FULLTEXT, "inc", "include", "I1", "the trial is reported", by="lee")
    assert cells()["inc"] == "include,yes,exclude,include,lee"
    assert cells()["uns"] == ",,,,"  # still undecided by a person: still hidden
    # the report leaves full-text screening: all five cells empty, not a half-filled row
    record_retrieval(flow.store, "inc", "not_retrieved", "withdrawn by the publisher", HUMAN)
    assert cells()["inc"] == ",,,,"


def test_the_prompt_judges_what_the_study_measures_not_its_subject() -> None:
    # #699: against a published review the agent kept papers that only mention the subject
    system = " ".join(SYSTEM_PROMPT.split())
    assert "Judge what the study itself does, not what its subject is near." in system
    assert (
        'is "met" only when that is among the report\'s own research questions, measured '
        "outcomes or reported results" in system
    )
    assert "a passing mention does not meet it" in system
    assert (
        "a trial that names better sleep as a reason to exercise but measures only fitness"
        in system
    )
    assert 'without studying it, is "met" for both' in system
    assert '"unclear" if it does not say what was measured' in system
    assert (
        'The reason for a "met" inclusion criterion names the research question, measure or '
        "result that meets it." in system
    )
