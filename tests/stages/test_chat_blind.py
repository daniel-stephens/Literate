"""The chat and the calibration papers nobody has answered yet (issue H5-12b, SPEC §2 rule 5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from starlette.testclient import TestClient

from literate.core.answers import AnswerError, blind_papers
from literate.core.flow import ProjectFlow
from literate.core.views import checkpoint_view
from literate.runtime.base import ToolCall
from literate.runtime.codex_adapter import CodexRuntime
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.runtime.mcp_server import SUBMIT_TOOL, server_from_args
from literate.stages.chat import chat_turn
from tests.api.backends import ApiBackend
from tests.api.test_run import Factory, client, factory  # noqa: F401  (fixtures)
from tests.runtime.test_codex import Runner, _server_argv, _turn
from tests.stages.test_review import HUMAN, _output, _review, _to_review, verify_all

ANSWERS = [
    ("p-long", "Q1", True, "LongBench", "We introduce LongBench", 1),
    ("p-long", "Q2", False, "", None, None),
    ("p-long", "Q3", False, "", None, None),
]


@pytest.fixture(autouse=True)
def _sample(monkeypatch: pytest.MonkeyPatch) -> None:
    """p-long is the calibration paper; p-two is not."""
    for module in ("literate.core.answers", "literate.stages.review"):
        monkeypatch.setattr(f"{module}.review_calibration_sample", lambda store: ["p-long"])


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow, blank=False)
    return flow


def _read(flow: ProjectFlow, *calls: ToolCall, paper: str | None = None) -> str:
    """What the chat's tools gave back in one turn that makes ``calls``."""
    seen: list[str] = []

    def turn(messages: Any) -> FakeTurn:
        seen.append(json.dumps([m.model_dump(mode="json") for m in messages]))
        return FakeTurn.calls(*calls) if len(seen) == 1 else FakeTurn.final({"reply": "ok"})

    tracker = CostTracker(flow.store, budget_usd=5.0)
    assert chat_turn(flow, FakeRuntime(turn, tracker), tracker, "hello", paper=paper).ok
    return seen[1]


PAGES_OF_P_LONG = ToolCall(id="c1", name="read_paper_pages", arguments={"paper_id": "p-long"})
SEARCH = ToolCall(id="c2", name="search_paper_text", arguments={"query": "LongBench benchmark"})


def test_a_paper_is_blind_until_every_question_has_a_persons_answer(flow: ProjectFlow) -> None:
    assert blind_papers(flow.store) == ["p-long"]  # before the agent has answered, too
    flow.answer(ANSWERS[:1], by=HUMAN)
    assert blind_papers(flow.store) == ["p-long"]
    flow.answer(ANSWERS[1:], by=HUMAN)
    assert blind_papers(flow.store) == []


def test_verifying_the_agents_answers_releases_the_paper(flow: ProjectFlow) -> None:
    _review(flow, FakeTurn.final(_output()))
    assert blind_papers(flow.store) == ["p-long"]
    assert checkpoint_view(flow.store, "review").facts["chat_withheld"] == ["p-long"]
    verify_all(flow)
    assert blind_papers(flow.store) == []
    assert checkpoint_view(flow.store, "review").facts["chat_withheld"] == []


def test_nothing_is_blind_before_the_review_stage(tmp_path: Path) -> None:
    early = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    assert blind_papers(early.store) == []


def test_the_turn_refuses_a_blind_paper_and_writes_nothing(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([], tracker)
    with pytest.raises(AnswerError, match="calibration paper nobody has answered"):
        chat_turn(flow, runtime, tracker, "what does it say?", paper="p-long")
    assert flow.store.read("chat") == [] and runtime.tasks == []


def test_the_tools_withhold_a_blind_papers_text_and_say_so(flow: ProjectFlow) -> None:
    """Asking for it by title does not get round the refusal; other papers are read as before."""
    given = _read(flow, PAGES_OF_P_LONG)
    assert "We introduce LongBench" not in given and "calibration paper" in given
    found = _read(flow, SEARCH)
    assert "not_searched" in found and '\\"paper_id\\": \\"p-long\\"' not in found
    assert "p-two" in found  # the same text in a paper outside the sample is found


def test_the_codex_runtime_hands_the_withheld_papers_to_its_server(flow: ProjectFlow) -> None:
    """Codex rebuilds the tools in another process (#934 R1-1): the text is withheld there too,
    until the paper is answered."""

    def ask() -> tuple[str, str, bool]:
        """One chat turn; what the real server the command line names gave for each tool."""
        given: list[str] = []
        named: list[bool] = []

        def act(argv: list[str]) -> tuple[int, str, str]:
            server_argv = _server_argv(argv)
            named.append("--withheld" in server_argv)
            server = server_from_args(server_argv[3:])

            async def drive() -> None:
                async with create_connected_server_and_client_session(server) as session:
                    for call in (PAGES_OF_P_LONG, SEARCH):
                        result = await session.call_tool(call.name, call.arguments)
                        given.append(result.model_dump_json())
                    await session.call_tool(SUBMIT_TOOL, {"reply": "ok"})

            anyio.run(drive)
            return 0, _turn() + "\n", ""

        tracker = CostTracker(flow.store, budget_usd=5.0)
        runtime = CodexRuntime(tracker, runner=Runner(act))
        reply = chat_turn(flow, runtime, tracker, "What does p-long report?", model="gpt-5-mini")
        assert reply.ok, reply.reason
        return given[0], given[1], named[0]

    pages, found, named = ask()
    assert named and "We introduce LongBench" not in pages and "calibration paper" in pages
    assert "not_searched" in found and '\\"paper_id\\": \\"p-long\\"' not in found
    flow.answer(ANSWERS, by=HUMAN)
    pages, found, named = ask()
    assert not named and "We introduce LongBench" in pages
    assert "not_searched" not in found and '\\"paper_id\\": \\"p-long\\"' in found


def test_an_answered_paper_is_read_as_any_other(flow: ProjectFlow) -> None:
    flow.answer(ANSWERS, by=HUMAN)
    assert "We introduce LongBench" in _read(flow, PAGES_OF_P_LONG, paper="p-long")
    assert "not_searched" not in _read(flow, SEARCH)


def test_the_route_refuses_a_blind_paper_until_it_is_answered(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
) -> None:
    flow = backend.create("blind", "Blind", "scoping")
    _to_review(flow, blank=False)
    factory.runtime = FakeRuntime(
        [FakeTurn.final({"reply": "ok"})], CostTracker(flow.store, budget_usd=1.0)
    )
    body = {"text": "what does it say?", "paper": "p-long"}
    refused = client.post("/projects/blind/chat", json=body)
    assert refused.status_code == 422 and "nobody has answered" in refused.json()["detail"]
    assert client.get("/projects/blind/chat").json()["messages"] == []
    assert factory.runtime.tasks == []
    view = client.get("/projects/blind/checkpoints/review").json()
    assert view["chat_withheld"] == ["p-long"]
    flow.answer(ANSWERS, by=HUMAN)
    assert client.post("/projects/blind/chat", json=body).json()["ok"]
