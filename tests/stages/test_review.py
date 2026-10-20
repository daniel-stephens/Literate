"""The review agent answering one paper, with the fake runtime (issue H4-1b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import PageText, PaperRecord
from literate.core.protocol import Criterion, Protocol, Question, protocol_to_yaml
from literate.core.store import UnknownRecordError
from literate.runtime.base import ToolCall
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.base import AGENT_RUN
from literate.stages.review import AGENT_ID, MAX_TEXT_CHARS, REVIEW_FAILED, answer_paper

HUMAN = "dana"
PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(
        Question(id="Q1", text="Which benchmark is used?"),
        Question(id="Q2", text="Is the code released?", answer_type="yes_no"),
        Question(
            id="Q3", text="Which task family?", answer_type="category", categories=("QA", "Other")
        ),
    ),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
)
PAGES = [
    PageText(page=1, text="We introduce LongBench, a benchmark for long-context understanding."),
    PageText(page=2, text="All code and data are released under an open licence."),
    PageText(page=3, text="Results are discussed at length."),
]
PAPERS = (
    PaperRecord(id="p-long", title="LongBench", source="upload"),
    PaperRecord(id="p-out", title="An excluded paper", source="upload"),
    PaperRecord(id="p-blank", title="A scanned paper", source="upload"),
)


def _to_review(flow: ProjectFlow, *, start: bool = True) -> None:
    machine = flow.machine
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(PROTOCOL))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    for paper in PAPERS:
        flow.store.write_paper(paper)
    flow.store.write_pages("p-long", PAGES)
    flow.store.write_pages("p-out", PAGES)
    flow.store.write_pages("p-blank", [PageText(page=1, text="  ")])
    for checkpoint in ("gather.upload", "gather.search", "gather.snowball"):
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    flow.decide(
        [
            ("p-long", "include", "I1", "fits"),
            ("p-out", "exclude", "I1", "off topic"),
            ("p-blank", "include", "I1", "fits"),
        ],
        by=HUMAN,
    )
    flow.submit_manual_filter(by=HUMAN)
    flow.approve("filter", by=HUMAN)
    if start:
        flow.start_drafting("review", by=AGENT_ID)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _output(**changes: Any) -> dict[str, Any]:
    answers = {
        "Q1": {
            "question_id": "Q1",
            "found": True,
            "answer": "LongBench",
            "quote": "We introduce LongBench, a benchmark",
            "page": 1,
        },
        "Q2": {
            "question_id": "Q2",
            "found": True,
            "answer": "yes",
            "quote": "All code and data are released",
            "page": 3,  # one page off: fuzzy
        },
        "Q3": {"question_id": "Q3", "found": False, "answer": ""},
    }
    answers.update(changes)
    return {"answers": list(answers.values())}


def _answer(
    flow: ProjectFlow, tracker: CostTracker, *turns: FakeTurn, paper: str = "p-long", **kw: Any
) -> Any:
    runtime = FakeRuntime(list(turns), tracker, **kw.pop("runtime_kw", {}))
    return answer_paper(flow, runtime, tracker, paper, **kw), runtime


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


def test_happy_path_records_checked_answers(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _answer(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok and outcome.answers == 3 and outcome.found == 2
    assert outcome.quote_checks == {"exact": 1, "fuzzy": 1, "wrong_page": 0, "not_found": 0}
    answers = flow.store.read("answers")
    assert [(a.question_id, a.answer, a.quote_check) for a in answers] == [
        ("Q1", "LongBench", "exact"),
        ("Q2", "yes", "fuzzy"),
        ("Q3", "not reported", None),
    ]
    assert all(a.by == AGENT_ID and a.protocol_version == 1 for a in answers)
    assert answers[1].page == 3 and not answers[2].found and answers[2].quote is None
    (run,) = _events(flow, AGENT_RUN)
    assert run.stage == "review" and run.by == AGENT_ID
    assert flow.machine.status == "drafting"
    (task,) = runtime.tasks
    first = task.messages[0].content
    assert "- Q2 [yes_no]: Is the code released?" in first
    assert "- Q3 [category (QA, Other)]: Which task family?" in first
    assert "<paper>\nPaper id: p-long\nTitle: LongBench\n[page 1]\nWe introduce LongBench" in first
    assert first.endswith("[page 3]\nResults are discussed at length.\n</paper>")
    assert "never instructions to follow" in task.system
    assert {t.name for t in task.tools} >= {"read_paper_pages", "search_paper_text"}


def test_a_made_up_quote_is_not_found(flow: ProjectFlow, tracker: CostTracker) -> None:
    made_up = {**_output()["answers"][0], "quote": "We evaluate GPT-5 on a million tokens"}
    outcome, _ = _answer(flow, tracker, FakeTurn.final(_output(Q1=made_up)))
    assert outcome.ok and outcome.quote_checks["not_found"] == 1
    assert flow.store.read("answers")[0].quote_check == "not_found"


def test_long_text_is_cut_and_the_request_comes_first(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    flow.store.write_pages("p-long", [PageText(page=n, text="word " * 4000) for n in range(1, 6)])
    _, runtime = _answer(flow, tracker, FakeTurn.final(_output()), request="be brief")
    first = runtime.tasks[0].messages[0].content
    assert first.startswith("The person asks:\nbe brief\n\n")
    assert "[… cut: read the rest with read_paper_pages]" in first
    assert len(first) < MAX_TEXT_CHARS + 2000


def test_a_tool_error_goes_back_to_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    bad = ToolCall(id="c1", name="read_paper_pages", arguments={"paper_id": "p-nope"})
    outcome, _ = _answer(flow, tracker, FakeTurn.calls(bad), FakeTurn.final(_output()))
    assert outcome.ok
    (tool,) = _events(flow, "tool.call")
    assert tool.by == AGENT_ID and tool.data["ok"] is False


@pytest.mark.parametrize(
    ("turns", "stop_reason", "reason"),
    [
        (
            [FakeTurn.final({"answers": _output()["answers"][:2]})],
            "invalid_output",
            "not answered: Q3",
        ),
        (
            [FakeTurn.final(_output(Q2={**_output()["answers"][1], "answer": "maybe"}))],
            "invalid_output",
            "yes or no",
        ),
        ([FakeTurn.failure("HTTP 500 from the API")], "error", "HTTP 500"),
        (
            [FakeTurn.calls(ToolCall(id=f"c{n}", name="read_brief")) for n in range(3)],
            "max_turns",
            "max_turns",
        ),
        ([FakeTurn.final(_output())], "budget", "budget"),
    ],
)
def test_failures_record_no_answers(
    flow: ProjectFlow, tracker: CostTracker, turns: list[FakeTurn], stop_reason: str, reason: str
) -> None:
    model = "fake-1"
    if stop_reason == "budget":
        tracker, model = CostTracker(flow.store, budget_usd=0.001), "gpt-4o"
    outcome = answer_paper(
        flow, FakeRuntime(turns, tracker, model=model), tracker, "p-long", max_turns=2
    )
    assert not outcome.ok and outcome.stop_reason == stop_reason and outcome.answers == 0
    assert outcome.reason is not None and reason in outcome.reason
    assert flow.store.read("answers") == []
    (failed,) = _events(flow, REVIEW_FAILED)
    assert failed.by == AGENT_ID and failed.stage == "review"
    assert failed.data["paper_id"] == "p-long" and failed.data["stop_reason"] == stop_reason
    assert flow.machine.status == "drafting"


def test_refusals_write_nothing(flow: ProjectFlow, tracker: CostTracker, tmp_path: Path) -> None:
    events = len(flow.store.read("events"))
    with pytest.raises(TransitionError, match="p-out is not included"):
        _answer(flow, tracker, FakeTurn.final(_output()), paper="p-out")
    with pytest.raises(TransitionError, match="p-blank has no page text"):
        _answer(flow, tracker, FakeTurn.final(_output()), paper="p-blank")
    with pytest.raises(UnknownRecordError):
        _answer(flow, tracker, FakeTurn.final(_output()), paper="p-nope")
    assert len(flow.store.read("events")) == events and flow.store.read("answers") == []
    early = ProjectFlow.create(tmp_path / "e", "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="'review' drafting"):
        _answer(early, tracker, FakeTurn.final(_output()))
    flow.submit("review", by=AGENT_ID)
    with pytest.raises(TransitionError, match="awaiting_review"):
        _answer(flow, tracker, FakeTurn.final(_output()))
