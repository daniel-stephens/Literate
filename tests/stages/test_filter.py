"""The filter agent screening one paper, with the fake runtime (issue H3-1a)."""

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
from literate.stages.filter import AGENT_ID, MAX_TEXT_CHARS, SCREENING_FAILED, screen_paper

HUMAN = "dana"
PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(Question(id="Q1", text="Which benchmark?"),),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    exclusion=(Criterion(id="E1", text="Not in English"),),
)
PAPERS = [
    PaperRecord(
        id="p-abs",
        title="A long-context benchmark",
        year=2025,
        venue="ACL",
        abstract="We evaluate  large language models\non 100k-token inputs.",
    ),
    PaperRecord(id="p-text", title="A PDF without an abstract", source="upload"),
]


def _to_filter(flow: ProjectFlow, protocol: Protocol = PROTOCOL) -> None:
    machine = flow.machine  # the gather steps are not under test: the machine alone moves on
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(protocol))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    for paper in PAPERS:
        flow.store.write_paper(paper)
    flow.store.write_pages(
        "p-text", [PageText(page=1, text="Intro " * 1000), PageText(page=2, text="")]
    )
    for checkpoint in ("gather.upload", "gather.search", "gather.snowball"):
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    flow.start_drafting("filter", by=AGENT_ID)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_filter(flow)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _output(i1: str = "met", e1: str = "not_met", confidence: float = 0.9) -> dict[str, Any]:
    return {
        "checks": [
            {"id": "E1", "verdict": e1, "reason": "Written in English."},
            {"id": "I1", "verdict": i1, "reason": "Evaluates GPT-4 and Llama."},
        ],
        "reason": "An LLM evaluation on long inputs.",
        "confidence": confidence,
    }


def _screen(
    flow: ProjectFlow, tracker: CostTracker, *turns: FakeTurn, paper: str = "p-abs", **kw: Any
) -> Any:
    runtime = FakeRuntime(list(turns), tracker, **kw.pop("runtime_kw", {}))
    return screen_paper(flow, runtime, tracker, paper, **kw), runtime


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


def test_happy_path_records_a_draft_decision(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _screen(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok and outcome.decision == "include" and outcome.criterion == "I1,E1"
    (decision,) = flow.store.read("decisions")
    assert decision.paper_id == "p-abs" and decision.stage == "filter" and decision.by == AGENT_ID
    assert decision.decision == "include" and decision.criterion == "I1,E1"
    assert decision.reason == "An LLM evaluation on long inputs." and decision.confidence == 0.9
    assert decision.protocol_version == 1
    assert [(c.id, c.verdict) for c in decision.checks] == [("I1", "met"), ("E1", "not_met")]
    (run,) = _events(flow, AGENT_RUN)
    assert run.by == AGENT_ID and run.stage == "filter" and run.data["stop_reason"] == "completed"
    assert flow.machine.status == "drafting"  # one paper never submits the checkpoint
    (task,) = runtime.tasks
    first = task.messages[0].content
    assert "Review question: How are LLMs evaluated on long documents?" in first
    assert "- I1 (include if met): Evaluates an LLM" in first
    assert "- E1 (exclude if met): Not in English" in first
    assert "Title: A long-context benchmark" in first and "Year: 2025" in first
    assert "Venue: ACL" in first
    assert "Abstract: We evaluate large language models on 100k-token inputs." in first
    assert {t.name for t in task.tools} == {
        "read_brief",
        "read_protocol",
        "list_papers",
        "read_paper_pages",
        "search_paper_text",
    }


@pytest.mark.parametrize(
    ("i1", "e1", "decision", "criterion"),
    [("met", "met", "exclude", "E1"), ("unclear", "not_met", "unsure", "I1")],
)
def test_the_decision_follows_the_checklist(
    flow: ProjectFlow, tracker: CostTracker, i1: str, e1: str, decision: str, criterion: str
) -> None:
    outcome, _ = _screen(flow, tracker, FakeTurn.final(_output(i1=i1, e1=e1)))
    assert outcome.decision == decision and outcome.criterion == criterion
    assert flow.store.read("decisions")[-1].decision == decision


def test_no_abstract_shows_the_start_of_the_text(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _screen(flow, tracker, FakeTurn.final(_output()), paper="p-text")
    assert outcome.ok
    first = runtime.tasks[0].messages[0].content
    assert "No abstract. The start of the paper's text:\n[page 1] Intro" in first
    assert first.endswith(" [… cut]") and "[page 2]" not in first
    text = first.split("start of the paper's text:\n", 1)[1]
    assert len(text) == MAX_TEXT_CHARS + len(" [… cut]")


def test_no_abstract_and_no_text(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.store.write_paper(PaperRecord(id="p-bare", title="Only a title"))
    _, runtime = _screen(flow, tracker, FakeTurn.final(_output()), paper="p-bare")
    assert runtime.tasks[0].messages[0].content.endswith("No abstract or text.")


def test_a_tool_error_goes_back_to_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    bad = ToolCall(id="c1", name="read_paper_pages", arguments={"paper_id": "p-nope"})
    outcome, _ = _screen(flow, tracker, FakeTurn.calls(bad), FakeTurn.final(_output()))
    assert outcome.ok
    (tool,) = _events(flow, "tool.call")
    assert tool.by == AGENT_ID and tool.data["ok"] is False


@pytest.mark.parametrize(
    ("turns", "stop_reason", "reason"),
    [
        ([FakeTurn.final({"checks": [], "reason": "x"})], "invalid_output", "schema"),
        (
            [FakeTurn.final({**_output(), "checks": _output()["checks"][:1]})],
            "invalid_output",
            "not judged: I1",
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
def test_failures_record_no_decision(
    flow: ProjectFlow, tracker: CostTracker, turns: list[FakeTurn], stop_reason: str, reason: str
) -> None:
    model = "fake-1"
    if stop_reason == "budget":
        tracker, model = CostTracker(flow.store, budget_usd=0.001), "gpt-4o"
    outcome = screen_paper(
        flow, FakeRuntime(turns, tracker, model=model), tracker, "p-abs", max_turns=2
    )
    assert not outcome.ok and outcome.stop_reason == stop_reason and outcome.decision is None
    assert outcome.reason is not None and reason in outcome.reason
    assert flow.store.read("decisions") == []
    (failed,) = _events(flow, SCREENING_FAILED)
    assert failed.by == AGENT_ID and failed.stage == "filter"
    assert failed.data["paper_id"] == "p-abs" and failed.data["stop_reason"] == stop_reason
    assert reason in failed.data["reason"]
    assert flow.machine.status == "drafting"  # the checkpoint is not failed by one paper
    assert len(_events(flow, AGENT_RUN)) == 1


def test_a_runtime_that_raises_is_a_recorded_failure(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    class Broken:
        name = "broken"

        def run(self, task: Any, tools: Any) -> Any:
            raise RuntimeError("connection reset")

    outcome = screen_paper(flow, Broken(), tracker, "p-abs")  # type: ignore[arg-type]
    assert not outcome.ok and outcome.stop_reason == "error"
    assert "connection reset" in (outcome.reason or "")
    assert _events(flow, SCREENING_FAILED)[0].data["paper_id"] == "p-abs"


def test_refusals_write_nothing(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="'filter' drafting"):
        _screen(flow, tracker, FakeTurn.final(_output()))
    _to_filter(flow)
    events = len(flow.store.read("events"))
    with pytest.raises(UnknownRecordError):
        _screen(flow, tracker, FakeTurn.final(_output()), paper="p-nope")
    flow.store.update_meta(protocol_version=0)
    with pytest.raises(TransitionError, match="no adopted protocol"):
        _screen(flow, tracker, FakeTurn.final(_output()))
    assert len(flow.store.read("events")) == events and flow.store.read("decisions") == []


def test_a_protocol_without_criteria_is_refused(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "bare", "Bare", "scoping")
    _to_filter(flow, PROTOCOL.model_copy(update={"inclusion": (), "exclusion": ()}))
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="no inclusion or exclusion criteria"):
        _screen(flow, tracker, FakeTurn.final(_output()))


def test_awaiting_review_is_refused(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.submit("filter", by=AGENT_ID)
    with pytest.raises(TransitionError, match="awaiting_review"):
        _screen(flow, tracker, FakeTurn.final(_output()))
