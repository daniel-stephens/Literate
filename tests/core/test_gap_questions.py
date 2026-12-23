"""Review answers extract questions; synthesis answers gap and research questions (H1-9b2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.amend import amend_protocol
from literate.core.answers import (
    AnswerError,
    adopted_questions,
    answered_papers,
    latest_agent_answers,
    review_calibration_report,
    review_calibration_sample,
    review_output_rules,
)
from literate.core.flow import PROTOCOL_ADOPTED, PROTOCOL_AMENDED, ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import Event
from literate.core.protocol import Protocol, protocol_to_yaml
from literate.core.synthesis import SynthesisError, render_report, synthesis_from_output
from literate.core.versions import review_base, review_versions
from literate.core.views import checkpoint_view
from literate.export.citations import citation_keys
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.review import paper_message
from literate.stages.synthesis import run_synthesis, synthesis_message
from tests.stages.test_review import HUMAN, PAGES, PAPERS, PROTOCOL, _to_review, verify_all

GAP_TEXT = "Which document lengths are never tested?"
RQ_PROTOCOL = Protocol.model_validate(
    {
        **PROTOCOL.model_dump(),
        "research_questions": [
            {"id": "RQ1", "text": "Which benchmarks are used?"},
            {"id": "RQ2", "text": "What is left untested?"},
        ],
        "questions": [
            {**PROTOCOL.questions[0].model_dump(), "serves": ["RQ1"]},
            {**PROTOCOL.questions[1].model_dump(), "serves": ["RQ1", "RQ2"]},
            PROTOCOL.questions[2].model_dump(),  # serves no research question
            {"id": "Q4", "text": GAP_TEXT, "kind": "gap", "serves": ["RQ2"]},
        ],
    }
)
ANSWERS = [
    ("p-long", "Q1", True, "LongBench", "We introduce LongBench, a benchmark", 1),
    ("p-long", "Q2", True, "yes", "All code and data are released", 2),
    ("p-long", "Q3", False, "", None, None),
    ("p-two", "Q1", True, "LongBench", "We introduce LongBench", 1),
    ("p-two", "Q2", False, "", None, None),
    ("p-two", "Q3", True, "QA", "Results are discussed at length.", 3),
]


def _synthesis(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "overview": "Two papers, one benchmark.",
        "questions": [
            {
                "question_id": "Q1",
                "summary": "Both use LongBench.",
                "themes": [{"name": "Shared", "description": "One.", "papers": ["p-long"]}],
            },
            {"question_id": "Q2", "summary": "Code is released."},
            {"question_id": "Q3", "summary": "Mostly QA."},
            {"question_id": "Q4", "summary": "Nothing beyond 128k.", "gaps": ["No 1M inputs."]},
        ],
        "research_questions": [
            {"research_question_id": "RQ1", "answer": "LongBench, released."},
            {"research_question_id": "RQ2", "answer": "Very long inputs."},
        ],
    }
    output.update(changes)
    return output


def _adopt(flow: ProjectFlow, protocol: Protocol) -> None:
    store = flow.store
    version = store.write_version("protocol", protocol_to_yaml(protocol))
    store.update_meta(protocol_version=version)
    store.append(
        "events", Event(kind=PROTOCOL_ADOPTED, stage="scoping", by=HUMAN, data={"version": version})
    )


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``review`` (not started) under :data:`RQ_PROTOCOL`, people's answers to Q1 to Q3."""
    flow = ProjectFlow.create(tmp_path, "gaps", "Gap demo", "scoping")
    _to_review(flow, start=False, blank=False)
    _adopt(flow, RQ_PROTOCOL)
    flow.answer(ANSWERS, by=HUMAN)
    return flow


def _to_done(flow: ProjectFlow) -> None:
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome = run_synthesis(flow, FakeRuntime([FakeTurn.final(_synthesis())], tracker), tracker)
    assert outcome.ok, outcome.reason
    flow.approve("synthesis", by=HUMAN)


# ---- review --------------------------------------------------------------------------------------


def test_review_asks_and_needs_only_extract_questions(flow: ProjectFlow) -> None:
    message = paper_message(RQ_PROTOCOL, PAPERS[0], PAGES)
    assert "- Q3 [category" in message and "Q4" not in message and GAP_TEXT not in message
    rules = review_output_rules(RQ_PROTOCOL)["properties"]["answers"]
    assert rules["minItems"] == rules["maxItems"] == 3
    assert rules["items"]["properties"]["question_id"]["enum"] == ["Q1", "Q2", "Q3"]
    assert adopted_questions(flow.store) == ["Q1", "Q2", "Q3"]
    assert [q["id"] for q in checkpoint_view(flow.store, "review").facts["questions"]] == [
        "Q1",
        "Q2",
        "Q3",
    ]


def test_a_person_cannot_answer_a_gap_question_per_paper(flow: ProjectFlow) -> None:
    with pytest.raises(AnswerError, match="Q4 is a gap question"):
        flow.answer([("p-long", "Q4", True, "none", "We introduce LongBench", 1)], by=HUMAN)


def test_the_review_is_complete_without_gap_answers(flow: ProjectFlow) -> None:
    assert latest_agent_answers(flow.store) == {}  # the agent answered nothing
    assert answered_papers(flow.store, RQ_PROTOCOL) == {"p-long", "p-two"}  # people did (H8-9)
    flow.submit_manual_review(by=HUMAN)  # every extract question answered by people
    flow.approve("review", by=HUMAN)
    assert flow.machine.current_checkpoint == "synthesis"


# ---- synthesis -----------------------------------------------------------------------------------


def test_the_synthesis_agent_sees_research_and_gap_questions(flow: ProjectFlow) -> None:
    message = synthesis_message(flow.store, RQ_PROTOCOL)
    assert (
        "Research questions (answer each in research_questions):\n"
        "- RQ1: Which benchmarks are used? (served by Q1, Q2)\n"
        "- RQ2: What is left untested? (served by Q2, Q4)"
    ) in message
    assert (
        "Gap questions (no per-paper answers; answer each across all the papers below):\n"
        f"- Q4: {GAP_TEXT}" in message
    )
    assert "Q3 [category]: Which task family?" in message
    assert "Q4 [" not in message  # no per-paper block for a gap question


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"research_questions": [{"research_question_id": "RQ1", "answer": "a"}]},
            "research questions not answered: RQ2",
        ),
        ({"research_questions": []}, "research questions not answered: RQ1, RQ2"),
        (
            {
                "research_questions": [
                    {"research_question_id": r, "answer": "a"} for r in ("RQ1", "RQ2", "RQ3")
                ]
            },
            "research questions not in the protocol: RQ3",
        ),
        (
            {
                "research_questions": [
                    {"research_question_id": r, "answer": "a"} for r in ("RQ1", "RQ1", "RQ2")
                ]
            },
            "research questions answered more than once: RQ1",
        ),
    ],
)
def test_every_research_question_is_answered_once(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(SynthesisError, match=message):
        synthesis_from_output(_synthesis(**changes), RQ_PROTOCOL, {"p-long", "p-two"})


@pytest.mark.parametrize(
    ("research_questions", "reason"),
    [
        (
            [
                {"research_question_id": "RQ1", "answer": "LongBench."},
                {"research_question_id": "RQ9", "answer": "Invented."},
            ],
            "has no entry for RQ2; answer each one exactly once",  # RQ9 takes RQ2's place
        ),
        (
            [{"research_question_id": "RQ1", "answer": "LongBench."}],
            "has 1 items, needs at least 2",
        ),
        (
            [
                {"research_question_id": "RQ1", "answer": "LongBench."},
                {"research_question_id": "RQ1", "answer": "Again."},
            ],
            "has no entry for RQ2; answer each one exactly once",
        ),
    ],
)
def test_a_research_question_mismatch_gets_a_correction_turn(
    flow: ProjectFlow, research_questions: list[dict[str, str]], reason: str
) -> None:
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    seen: list[str] = []
    turns = [
        FakeTurn.final(_synthesis(research_questions=research_questions)),
        FakeTurn.final(_synthesis()),
    ]

    def script(messages: list[Any]) -> FakeTurn | None:
        seen.extend(str(m.model_dump()) for m in messages[1:])
        return turns.pop(0) if turns else None

    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome = run_synthesis(flow, FakeRuntime(script, tracker), tracker)
    assert outcome.ok, outcome.reason
    assert any(reason in text for text in seen)  # the rejection named the problem


def test_a_gap_question_must_be_synthesised(flow: ProjectFlow) -> None:
    output = _synthesis()
    output["questions"] = output["questions"][:3]
    with pytest.raises(SynthesisError, match="not synthesised: Q4"):
        synthesis_from_output(output, RQ_PROTOCOL, {"p-long", "p-two"})


def test_the_report_is_grouped_by_research_question(flow: ProjectFlow) -> None:
    output = _synthesis()
    output["research_questions"].reverse()  # put back in protocol order
    synthesis = synthesis_from_output(output, RQ_PROTOCOL, {"p-long", "p-two"})
    assert [r.research_question_id for r in synthesis.research_questions] == ["RQ1", "RQ2"]
    report = render_report(synthesis, flow.store, RQ_PROTOCOL)
    key = citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])["p-long"]
    assert (
        "## RQ1. Which benchmarks are used?\n\nLongBench, released.\n\n"
        "### Q1. Which benchmark is used?\n\nBoth use LongBench.\n\n"
        f"#### Themes\n\n- **Shared**: One. [{key}]\n\n"
        "### Q2. Is the code released?\n\n*Also serves RQ2.*\n\nCode is released.\n\n"
        "## RQ2. What is left untested?\n\nVery long inputs.\n\n"
        f"### Q4. {GAP_TEXT} (across the papers)\n\nNothing beyond 128k.\n\n"
        "#### Gaps\n\n- No 1M inputs.\n\n"
        "## Other questions\n\n### Q3. Which task family?\n\nMostly QA.\n\n"
        "## Quote and claim checks"
    ) in report
    evidence = report.split("## Evidence", 1)[1]
    assert "- Q1: LongBench" in evidence and "- Q4" not in evidence


def test_no_included_papers_still_answers_each_research_question(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    machine = flow.machine
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(RQ_PROTOCOL))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    for checkpoint in ("gather.upload", "gather.search", "gather.snowball", "filter", "review"):
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([], tracker)
    outcome = run_synthesis(flow, runtime, tracker)
    assert outcome.ok and outcome.stop_reason == "no_papers" and runtime.tasks == []
    report = flow.store.read_version("report", 1)
    assert "## RQ1. Which benchmarks are used?\n\nNo included papers." in report
    assert "## RQ2. What is left untested?\n\nNo included papers." in report


# ---- amendments ----------------------------------------------------------------------------------


def _amended(**question4: Any) -> str:
    data = RQ_PROTOCOL.model_dump(mode="json")
    data["questions"][3] = {**data["questions"][3], **question4}
    return protocol_to_yaml(Protocol.model_validate(data))


def test_amending_a_gap_question_after_synthesis_goes_back_to_synthesis(flow: ProjectFlow) -> None:
    _to_done(flow)
    amendment = amend_protocol(
        flow, _amended(text="Which inputs are never tested?"), "wider", HUMAN
    )
    assert amendment.went_back_to == "synthesis"
    assert flow.machine.current_checkpoint == "synthesis"


def test_rewording_a_research_question_goes_back_to_synthesis(flow: ProjectFlow) -> None:
    _to_done(flow)
    data = RQ_PROTOCOL.model_dump(mode="json")
    data["research_questions"][0] = {"id": "RQ1", "text": "Which benchmarks, and why?"}
    text = protocol_to_yaml(Protocol.model_validate(data))
    assert amend_protocol(flow, text, "sharper", HUMAN).went_back_to == "synthesis"


def test_amending_an_extract_question_after_synthesis_goes_back_to_review(
    flow: ProjectFlow,
) -> None:
    _to_done(flow)
    data = RQ_PROTOCOL.model_dump(mode="json")
    data["questions"][0] = {**data["questions"][0], "text": "Which benchmarks are used?"}
    text = protocol_to_yaml(Protocol.model_validate(data))
    assert amend_protocol(flow, text, "plural", HUMAN).went_back_to == "review"


def test_turning_an_extract_question_into_a_gap_goes_back_to_review(flow: ProjectFlow) -> None:
    _to_done(flow)
    data = RQ_PROTOCOL.model_dump(mode="json")
    data["questions"][0] = {**data["questions"][0], "kind": "gap"}
    text = protocol_to_yaml(Protocol.model_validate(data))
    assert amend_protocol(flow, text, "across", HUMAN).went_back_to == "review"


def _to_synthesis_awaiting(flow: ProjectFlow) -> None:
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    assert run_synthesis(flow, FakeRuntime([FakeTurn.final(_synthesis())], tracker), tracker).ok
    assert flow.machine.status == "awaiting_review"


def test_amending_while_the_report_awaits_sign_off_sends_it_back(flow: ProjectFlow) -> None:
    _to_synthesis_awaiting(flow)
    amendment = amend_protocol(
        flow, _amended(text="Which inputs are never tested?"), "wider", HUMAN
    )
    assert amendment.went_back_to == "synthesis"
    assert flow.machine.current_checkpoint == "synthesis"
    assert flow.machine.status == "sent_back"
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_synthesis())], tracker)
    assert run_synthesis(flow, runtime, tracker).ok  # the new report, under the amended protocol
    assert "Which inputs are never tested?" in runtime.tasks[0].messages[0].content
    flow.approve("synthesis", by=HUMAN)
    assert flow.machine.current_checkpoint == "done"


def test_a_report_drafted_under_an_older_protocol_is_never_submitted(flow: ProjectFlow) -> None:
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)

    def amend_mid_run(messages: list[Any]) -> FakeTurn:  # a person amends while the agent runs
        amend_protocol(flow, _amended(text="Which inputs are never tested?"), "wider", HUMAN)
        return FakeTurn.final(_synthesis())

    outcome = run_synthesis(flow, FakeRuntime(amend_mid_run, tracker), tracker)
    assert not outcome.ok and outcome.stop_reason == "protocol_amended"
    assert "while synthesis ran on v2" in (outcome.reason or "")
    assert flow.machine.status == "failed" and flow.store.read_latest("report") is None


def test_the_gate_refuses_a_report_submitted_before_an_amendment(flow: ProjectFlow) -> None:
    _to_synthesis_awaiting(flow)
    flow.store.append(  # an amendment recorded without its send-back (the belt and the braces)
        "events", Event(kind=PROTOCOL_AMENDED, stage="synthesis", by=HUMAN, data={})
    )
    with pytest.raises(TransitionError, match="amended after this report was written"):
        flow.approve("synthesis", by=HUMAN)


def test_the_review_calibration_needs_only_extract_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages import test_review_gates as gates

    monkeypatch.setattr(gates, "PROTOCOL", RQ_PROTOCOL)
    flow = gates._flow(tmp_path)
    sample = review_calibration_sample(flow.store)
    outcome, _ = gates._run(flow)  # the agent answers Q1 to Q3 on the sample
    assert outcome.stop_reason == "needs_verification"
    verify_all(flow)  # a person checks Q1 to Q3; nobody answers the gap question Q4
    report = review_calibration_report(flow.store, RQ_PROTOCOL)
    assert report.complete and report.compared == 3 * len(sample)
    assert gates._run(flow)[0].ok


def test_a_gap_question_change_keeps_the_review_calibration(flow: ProjectFlow) -> None:
    before = review_versions(flow.store)
    data = RQ_PROTOCOL.model_dump(mode="json")
    data["questions"][3] = {**data["questions"][3], "text": "Which inputs are never tested?"}
    data["questions"].append({"id": "Q5", "text": "Which domains are missing?", "kind": "gap"})
    _adopt(flow, Protocol.model_validate(data))
    assert review_versions(flow.store) == before | {flow.store.meta.protocol_version}
    assert review_base(flow.store) == min(before)


def test_an_amendment_while_the_report_is_written_fails_the_run(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.stages import synthesis as stage

    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    real = stage.report_with_checks

    def amend_then_render(*args: Any) -> Any:  # after the run's own check, before the submit
        amend_protocol(flow, _amended(text="Which inputs are never tested?"), "wider", HUMAN)
        return real(*args)

    monkeypatch.setattr(stage, "report_with_checks", amend_then_render)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome = run_synthesis(flow, FakeRuntime([FakeTurn.final(_synthesis())], tracker), tracker)
    assert not outcome.ok and outcome.stop_reason == "protocol_amended"
    assert "report v1 was written for protocol v2" in (outcome.reason or "")
    assert flow.machine.status == "failed"
