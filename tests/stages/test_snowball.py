"""The snowball step with the fake runtime and replayed lookups (issue H2-6b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.connectors.base import Connector, ConnectorUnavailableError
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.snowball import draft_from_yaml
from literate.runtime.base import ToolCall
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages import snowball
from literate.stages.base import AGENT_RUN, NOTES_HEADING
from literate.stages.snowball import AGENT_ID, run_snowball
from tests.connectors.test_citations import _openalex, _s2
from tests.stages.test_search import HUMAN, SEEDS, _to_gather_search

GO = "openalex-W2257979135"  # "Mastering the game of Go…", cites the Nature paper
LLAMA = "semantic_scholar-9da8ea6466d7142703d8771d8dcea44e19304abb"  # "The Llama 3 Herd of Models"


def provider(name: str) -> Connector:
    if name == "openalex":
        return _openalex([])
    if name == "semantic_scholar":
        return _s2([])
    raise ConnectorUnavailableError(f"{name} is off")


def off(name: str) -> Connector:
    raise ConnectorUnavailableError("offline")


def _to_snowball(flow: ProjectFlow) -> None:
    _to_gather_search(flow, SEEDS)
    machine = flow.machine  # skip the searches: the machine alone moves on
    machine.start_drafting("gather.search", by=HUMAN)
    machine.submit("gather.search", by=HUMAN)
    machine.approve("gather.search", by=HUMAN)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_snowball(flow)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _selection(*ids: str) -> dict[str, Any]:
    return {"selected": [{"id": i, "reason": f"I1: evaluates an LLM ({i})"} for i in ids]}


def _run(flow: ProjectFlow, tracker: CostTracker, *turns: FakeTurn, **kw: Any) -> Any:
    runtime = FakeRuntime(list(turns), tracker)
    kw.setdefault("provider", provider)
    return run_snowball(flow, runtime, tracker, limit=3, **kw), runtime


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


def _latest(flow: ProjectFlow) -> Any:
    latest = flow.store.read_latest("snowball")
    assert latest is not None
    return draft_from_yaml(latest[1])


# ---- happy path ----------------------------------------------------------------------------------


def test_happy_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(GO, LLAMA)))
    assert outcome.ok and outcome.draft_version == 1 and outcome.stop_reason == "completed"
    assert outcome.candidates == 12 and outcome.selected == 2
    assert flow.machine.current_checkpoint == "gather.snowball"
    assert flow.machine.status == "awaiting_review"
    draft = _latest(flow)
    assert len(draft.lookups) == 12  # 3 seeds, 2 sources, 2 directions
    runs = [flow.store.read_search_run(i) for i in draft.lookups]
    assert all(r.by == AGENT_ID and r.kind in ("references", "citations") for r in runs)
    assert sum(r.status == "skipped" for r in runs) == 4  # p-title has no DOI or arXiv id
    assert [s.id for s in draft.selected] == [GO, LLAMA]
    go = next(c for c in draft.candidates if c.id == GO)
    assert {(f.seed, f.direction, f.database) for f in go.found_by} == {
        ("p-doi", "citations", "openalex"),
        ("p-missed", "citations", "openalex"),
    }
    assert all(c.shown for c in draft.candidates)
    submit = _events(flow, "stage.submit")[-1]
    assert submit.by == AGENT_ID and submit.stage == "gather.snowball"
    assert submit.data["summary"] == "snowball v1: 12 lookups, 12 new candidates, 2 selected"
    (task,) = runtime.tasks
    first = task.messages[0].content
    assert "The adopted protocol (v1)" in first and "Which benchmark is used?" in first
    assert f"- {GO}: Mastering the game of Go" in first and "found as: citations of p-doi" in first
    assert "Candidates (12 shown):" in first
    assert "abstract: " in first and "…" in first  # abstracts are cut
    assert [t.name for t in task.tools] == [
        "fetch_citations",
        "fetch_references",
        "list_papers",
        "read_brief",
    ]


def test_nothing_new_skips_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _run(flow, tracker, provider=off)
    assert outcome.ok and outcome.stop_reason == "no_candidates" and outcome.candidates == 0
    assert runtime.tasks == [] and _events(flow, AGENT_RUN) == []
    draft = _latest(flow)
    assert draft.candidates == () and draft.selected == () and len(draft.lookups) == 12
    assert flow.machine.status == "awaiting_review"


def test_only_the_first_candidates_are_shown(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snowball, "MAX_SHOWN", 5)
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(GO)))
    assert outcome.ok
    draft = _latest(flow)
    assert sum(c.shown for c in draft.candidates) == 5 and len(draft.candidates) == 12
    assert "Candidates (5 shown, 7 more not shown):" in runtime.tasks[0].messages[0].content


# ---- send-back and resume ------------------------------------------------------------------------


def test_sent_back_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_selection(GO)))[0].ok
    flow.send_back("gather.snowball", "Go is off-topic; add the Llama paper", by=HUMAN)
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(LLAMA)))
    assert outcome.ok and outcome.draft_version == 2
    (task,) = runtime.tasks
    assert NOTES_HEADING in task.system and "Go is off-topic" in task.system
    first = task.messages[0].content
    assert "The latest snowball draft (v1)" in first and f"id: {GO}" in first
    assert [s.id for s in _latest(flow).selected] == [LLAMA]


def test_resumes_a_crashed_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.start_drafting("gather.snowball", by=AGENT_ID)
    assert _run(flow, tracker, FakeTurn.final(_selection()))[0].ok


# ---- failures ------------------------------------------------------------------------------------


def test_tool_error_is_returned_to_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    bad = ToolCall(
        id="c1", name="fetch_references", arguments={"paper_id": "p-nope", "database": "openalex"}
    )
    outcome, _ = _run(flow, tracker, FakeTurn.calls(bad), FakeTurn.final(_selection(GO)))
    assert outcome.ok
    (tool_event,) = _events(flow, "tool.call")
    assert tool_event.by == AGENT_ID and tool_event.data["ok"] is False


@pytest.mark.parametrize(
    ("turns", "stop_reason", "reason"),
    [
        ([FakeTurn.final({"selected": [{"id": GO}]})], "invalid_output", "invalid_output"),
        ([FakeTurn.final(_selection("openalex-W0"))], "invalid_output", "not shown candidates"),
        ([FakeTurn.final(_selection(GO, GO))], "invalid_output", "selected once"),
        ([FakeTurn.failure("HTTP 500 from the API")], "error", "HTTP 500"),
        (
            [FakeTurn.calls(ToolCall(id=f"c{n}", name="read_brief")) for n in range(3)],
            "max_turns",
            "max_turns",
        ),
        ([FakeTurn.final(_selection(GO))], "budget", "budget"),
    ],
)
def test_failures_fail_the_checkpoint(
    flow: ProjectFlow, tracker: CostTracker, turns: list[FakeTurn], stop_reason: str, reason: str
) -> None:
    model = "fake-1"
    if stop_reason == "budget":
        tracker, model = CostTracker(flow.store, budget_usd=0.001), "gpt-4o"
    outcome = run_snowball(
        flow,
        FakeRuntime(turns, tracker, model=model),
        tracker,
        provider=provider,
        limit=3,
        max_turns=2,
    )
    assert not outcome.ok and outcome.stop_reason == stop_reason
    assert outcome.reason is not None and reason in outcome.reason
    assert flow.machine.status == "failed"
    assert reason in _events(flow, "stage.fail")[-1].data["reason"]
    assert flow.store.read_latest("snowball") is None
    again = CostTracker(flow.store, budget_usd=5.0)
    assert _run(flow, again, FakeTurn.final(_selection(GO)))[0].ok


def test_a_broken_lookup_step_fails_the_checkpoint(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*args: Any, **kwargs: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "create_search_run", full_disk)
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(GO)))
    assert not outcome.ok and "no space left" in (outcome.reason or "")
    assert runtime.tasks == [] and flow.machine.status == "failed"


def test_wrong_checkpoint_or_no_protocol(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="not 'gather.snowball'"):
        _run(flow, tracker, FakeTurn.final(_selection()))
    _to_snowball(flow)
    flow.store.update_meta(protocol_version=0)
    with pytest.raises(TransitionError, match="no adopted protocol"):
        _run(flow, tracker, FakeTurn.final(_selection()))
    assert flow.machine.status == "not_started"
