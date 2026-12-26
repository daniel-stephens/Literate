"""The review's config over HTTP, runs that follow it, and the live database check (H5-2b)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from starlette.testclient import TestClient

from literate.api.config import CHECK_QUERY, check_all, check_connector
from literate.connectors.base import ConnectorError, ConnectorUnavailableError, SearchPage
from literate.core.models import PaperRecord
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend

HUMAN = "dana"


class Factory:
    """Builds fake runtimes; records the runtime names asked for and the runtimes built."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.built: list[FakeRuntime] = []
        self.budgets: list[float] = []

    def __call__(self, name: str, tracker: CostTracker) -> Any:
        self.asked.append(name)
        self.budgets.append(tracker.budget_usd)
        runtime = FakeRuntime(lambda messages: FakeTurn.final({"reply": "ok"}), tracker)
        self.built.append(runtime)
        return runtime


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")


@pytest.fixture
def factory() -> Factory:
    return Factory()


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, factory: Factory) -> TestClient:
    client = backend.client(factory)
    created = client.post(
        "/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"}
    )
    assert created.status_code == 201
    return client


def test_get_and_put(backend: ApiBackend, client: TestClient) -> None:
    assert client.get("/projects/demo/config").json() == {
        "runtime": None,
        "model": None,
        "base_url": None,
        "databases": None,
        "connection": None,
        "budget_usd": None,
    }
    body = {"by": HUMAN, "runtime": "openai", "model": "gpt-4.1", "databases": ["pubmed"]}
    saved = client.put("/projects/demo/config", json=body)
    assert saved.status_code == 200
    assert saved.json() == {
        "runtime": "openai",
        "model": "gpt-4.1",
        "base_url": None,
        "databases": ["pubmed"],
        "connection": None,
        "budget_usd": None,
    }
    assert client.get("/projects/demo/config").json() == saved.json()
    stored = backend.open("demo").read_config_text()  # config.yaml in the folder store
    assert stored is not None and "gpt-4.1" in stored


def test_put_refuses_bad_values(client: TestClient) -> None:
    bad = client.put("/projects/demo/config", json={"by": HUMAN, "databases": ["jstor"]})
    assert bad.status_code == 422 and "unknown database jstor" in bad.json()["detail"]
    agent = client.as_user("agent", "demo").put(
        "/projects/demo/config", json={"by": "agent", "runtime": "openai"}
    )
    assert agent.status_code == 409
    assert client.get("/projects/ghost/config").status_code == 404


def test_chat_is_told_the_paper_on_screen(
    backend: ApiBackend, client: TestClient, factory: Factory
) -> None:
    backend.open("demo").write_paper(PaperRecord(id="p1", title="Alpha", source="upload"))
    body = {"text": "what does it say?", "paper": "p1"}
    assert client.post("/projects/demo/chat", json=body).json()["ok"]
    assert 'p1: "Alpha"' in factory.built[0].tasks[0].system


@pytest.mark.parametrize(("paper", "code"), [("ghost", 404), ("../x", 422), ("a\x00", 422)])
def test_chat_refuses_an_unknown_paper_before_anything_is_written(
    client: TestClient, factory: Factory, paper: str, code: int
) -> None:
    refused = client.post("/projects/demo/chat", json={"text": "hi", "paper": paper})
    assert refused.status_code == code, refused.text
    assert client.get("/projects/demo/chat").json()["messages"] == []
    assert factory.asked == []  # no runtime was built


def test_chat_uses_the_review_config(client: TestClient, factory: Factory) -> None:
    client.put("/projects/demo/config", json={"by": HUMAN, "runtime": "fake", "model": "fake-1"})
    assert client.post("/projects/demo/chat", json={"text": "hi"}).status_code == 200
    assert factory.asked == ["fake"] and factory.built[0].tasks[0].model == "fake-1"
    # the request still wins
    assert client.post("/projects/demo/chat", json={"text": "hi", "model": "other"}).is_success
    assert factory.built[1].tasks[0].model == "other"


def test_runs_use_the_review_budget(
    client: TestClient, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    assert client.post("/projects/demo/chat", json={"text": "hi"}).is_success
    saved = client.put("/projects/demo/config", json={"by": HUMAN, "budget_usd": 4})
    assert saved.status_code == 200 and saved.json()["budget_usd"] == 4.0
    assert client.post("/projects/demo/chat", json={"text": "hi"}).is_success
    assert factory.budgets == [25.0, 4.0]
    too_much = client.put("/projects/demo/config", json={"by": HUMAN, "budget_usd": 26})
    assert too_much.status_code == 422 and "ceiling of $25.00" in too_much.json()["detail"]
    assert client.get("/projects/demo/config").json()["budget_usd"] == 4.0


def test_server_default_without_config(client: TestClient, factory: Factory) -> None:
    assert client.post("/projects/demo/chat", json={"text": "hi"}).status_code == 200
    assert factory.asked == ["fake"] and factory.built[0].tasks[0].model is None


# ---- the live check, with stand-in connectors (never the network) ----------------------------


class Stub:
    def __init__(self, outcome: object) -> None:
        self.outcome = outcome
        self.queries: list[tuple[str, int]] = []
        self.closed = False

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        self.queries.append((query, limit))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return SearchPage(records=[], total=int(str(self.outcome)))

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> Stub:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _factories(monkeypatch: pytest.MonkeyPatch, outcomes: dict[str, object]) -> dict[str, Stub]:
    built: dict[str, Stub] = {}

    def make(name: str) -> Any:
        def factory(env: object, transport: object) -> Stub:
            outcome = outcomes[name]
            if isinstance(outcome, ConnectorUnavailableError):
                raise outcome
            built[name] = Stub(outcome)
            return built[name]

        return factory

    monkeypatch.setattr("literate.api.config.FACTORIES", {name: make(name) for name in outcomes})
    return built


def test_check_reports_each_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _factories(
        monkeypatch,
        {
            "arxiv": 1200,
            "semantic_scholar": ConnectorError("semantic_scholar: HTTP 429"),
            "ieee": ConnectorUnavailableError("IEEE_API_KEY is not set"),
            "pubmed": RuntimeError("parser bug"),
        },
    )
    results = {r["name"]: r for r in check_all()}
    assert list(results) == ["arxiv", "semantic_scholar", "ieee", "pubmed"]  # search order
    assert results["arxiv"]["status"] == "ok" and results["arxiv"]["total"] == 1200
    assert results["semantic_scholar"] == {
        **results["semantic_scholar"],
        "status": "failed",
        "reason": "semantic_scholar: HTTP 429",
    }
    assert results["ieee"]["status"] == "skipped"
    assert results["ieee"]["reason"] == "IEEE_API_KEY is not set"
    assert results["pubmed"]["status"] == "failed"
    assert results["pubmed"]["reason"] == "unexpected RuntimeError: parser bug"
    assert built["arxiv"].queries == [(CHECK_QUERY, 1)] and built["arxiv"].closed
    assert built["pubmed"].closed  # closed even when the search raised


def test_check_reports_a_broken_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(env: object, transport: object) -> object:
        raise RuntimeError("factory bug")

    monkeypatch.setattr("literate.api.config.FACTORIES", {"arxiv": broken})
    assert check_all() == [
        {
            "name": "arxiv",
            "status": "failed",
            "reason": "unexpected RuntimeError: factory bug",
            "total": None,
            "ms": 0,
        }
    ]


def test_check_answers_within_its_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    class Slow(Stub):
        def search_page(self, query: str, limit: int = 10) -> SearchPage:
            release.wait(5)  # a database stuck in retries
            return SearchPage(records=[], total=1)

    monkeypatch.setattr(
        "literate.api.config.FACTORIES",
        {"arxiv": lambda env, transport: Stub(7), "pubmed": lambda env, transport: Slow(0)},
    )
    started = time.monotonic()
    results = {r["name"]: r for r in check_all(timeout=0.2)}
    release.set()
    assert time.monotonic() - started < 2
    assert results["arxiv"]["status"] == "ok"
    assert results["pubmed"] == {
        "name": "pubmed",
        "status": "failed",
        "reason": "no answer within 0.2 s",
        "total": None,
        "ms": 200,
    }


def test_check_with_a_failing_transport() -> None:
    """A real connector over a transport that always fails: failed, never raised."""
    transport = httpx2.MockTransport(lambda request: httpx2.Response(500))
    result = check_connector("crossref", env={}, transport=transport)
    assert result["status"] == "failed" and result["total"] is None
    assert check_connector("ieee", env={})["status"] == "skipped"


def test_check_one_database(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    built = _factories(monkeypatch, {"arxiv": 5, "pubmed": 6})
    response = client.post("/config/connectors/check", json={"names": ["pubmed"]})
    assert [r["name"] for r in response.json()["connectors"]] == ["pubmed"]
    assert list(built) == ["pubmed"]  # arxiv was not called
    bad = client.post("/config/connectors/check", json={"names": ["jstor"]})
    assert bad.status_code == 422 and "unknown database jstor" in bad.json()["detail"]


def test_check_route(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _factories(monkeypatch, {"arxiv": 5})
    response = client.post("/config/connectors/check")
    assert response.status_code == 200
    assert [r["name"] for r in response.json()["connectors"]] == ["arxiv"]
