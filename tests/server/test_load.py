"""Load and failure tests of the Django server (H10-7, SPEC §7).

A large review with several people at once, the worker killed in the middle of a screening run,
and a model provider that answers with rate limits. In each: nothing is lost, nothing is counted
twice, and the run resumes where it stopped. Everything runs on the fake runtime or a scripted
provider client; nothing here reaches a network.

The two tests of a large review take their size from ``LITERATE_LOAD_PAPERS``: 100 papers in
``make check``, so they run with every change, and 2,000 in ``make load`` (and CI's ``load`` job),
which takes a few minutes.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest
from django.db import connections
from openai.types.chat import ChatCompletion

from literate.api.jobs import CUT_OFF
from literate.core.calibration import calibration_sample
from literate.core.decisions import latest_agent_decisions, latest_human_decisions
from literate.core.flow import ProjectFlow
from literate.core.machine import StageMachine
from literate.core.models import PaperRecord
from literate.core.prisma import prisma
from literate.core.store_api import Store
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeTurn
from literate.runtime.openai_adapter import OpenAIRuntime
from literate.stages.filter import AGENT_ID
from tests.api.backends import ApiBackend, ApiClient
from tests.stages.test_filter import _output, _to_filter

PAPERS_ENV = "LITERATE_LOAD_PAPERS"
PAPERS = int(os.environ.get(PAPERS_ENV) or 100)
LIMITED_PAPERS = 120  # the rate-limit tests: enough for an outage in the middle of a run
RETRIES = 3  # the adapter's retries of a request the provider refused
STAGE_TRIES = 2  # run_filter screens a paper, and once more when that fails
PEOPLE = ("dana", "eli", "femi", "gus", "hana")
SUBMIT = json.loads(
    (
        Path(__file__).parents[1] / "runtime" / "fixtures" / "openai" / "submit_output.json"
    ).read_text()
)


class WorkerStopped(BaseException):
    """What the worker process dying looks like to the job: nothing after it runs."""


def _decision(paper_id: str) -> str:
    """What the paper deserves, for the agent and the people alike: two in three are included."""
    return "include" if int(paper_id[1:]) % 3 else "exclude"


def _row(paper_id: str) -> dict[str, str]:
    """A person's decision on the paper, as the page posts it."""
    decision = _decision(paper_id)
    criterion = "I1" if decision == "include" else "E1"
    return {"paper": paper_id, "decision": decision, "criterion": criterion, "reason": "read it"}


def _paper_in(messages: list[Any]) -> str:
    """The id of the paper a screening prompt is about."""
    number = re.search(r"Paper (\d+) on evaluating", str(messages))
    assert number, "the prompt names no paper"
    return f"p{int(number[1]):04d}"


def _screened(messages: list[Any]) -> FakeTurn:
    """The agent's answer for the paper in the prompt: the decision the paper deserves."""
    include = _decision(_paper_in(messages)) == "include"
    return FakeTurn.final(_output() if include else _output(e1="met"))


class Screener:
    """A runtime factory whose runtimes screen with ``answer``; counts the model calls made."""

    def __init__(self) -> None:
        self.calls = 0
        self.answer: Any = lambda call, messages: _screened(messages)
        self._lock = threading.Lock()

    def __call__(self, name: str, tracker: CostTracker) -> Any:
        from literate.runtime.fake import FakeRuntime

        def script(messages: list[Any]) -> FakeTurn:
            with self._lock:
                self.calls += 1
                call = self.calls
            turn: FakeTurn = self.answer(call, messages)
            return turn

        return FakeRuntime(script, tracker)


def _library(count: int) -> tuple[PaperRecord, ...]:
    return tuple(
        PaperRecord(
            id=f"p{i:04d}",
            title=f"Paper {i} on evaluating language models",
            authors=[f"Author {i}"],
            year=2000 + i % 25,
            abstract=f"Abstract {i}. " * 20,
        )
        for i in range(count)
    )


def _at_filter(backend: ApiBackend, count: int = PAPERS) -> ProjectFlow:
    """A project at the filter checkpoint with ``count`` papers and its calibration labelled."""
    flow = backend.create()
    _to_filter(flow, start=False, papers=_library(count))
    sample = calibration_sample(flow.store)
    flow.decide(
        [(r["paper"], r["decision"], r["criterion"], r["reason"]) for r in map(_row, sample)],
        by=PEOPLE[0],
    )
    return flow


def _wait(client: ApiClient, job_id: str, seconds: float = 300) -> dict[str, Any]:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        state = client.get(f"/projects/demo/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.05)
    raise AssertionError("the job did not finish")


def _run_to_the_end(client: ApiClient, by: str = PEOPLE[0]) -> dict[str, Any]:
    """Run the filter until it stops for something other than labels; the last run's result. When
    the run asks a person for labels (the blind check papers), ``by`` gives them, as on the page."""
    for _ in range(4):
        started = client.post("/projects/demo/checkpoints/filter/run", json={})
        assert started.status_code == 202, started.text
        job = _wait(client, started.json()["job_id"])
        assert job["state"] == "done", job
        result: dict[str, Any] = job["result"]
        if result["stop_reason"] != "needs_labels":
            return result
        rows = [_row(p) for p in result["missing"]]
        assert rows, result["reason"]
        labelled = client.post("/projects/demo/decisions", json={"by": by, "rows": rows})
        assert labelled.is_success, labelled.text
    raise AssertionError("the run kept asking for labels")


def _lose_messages(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Messages to the worker are lost: the jobs stay queued (the test runs them itself)."""
    from literate_server import jobs

    sent: list[int] = []
    monkeypatch.setattr(jobs.run, "delay", sent.append)
    return sent


def _screened_once(store: Store, count: int) -> None:
    """Every paper has the agent's decision, recorded once, and the flow counts each paper once."""
    by_agent = Counter(d.paper_id for d in store.read("decisions") if d.by == AGENT_ID)
    assert len(by_agent) == count
    assert set(by_agent.values()) == {1}, [p for p, n in by_agent.items() if n > 1][:5]
    assert len(latest_agent_decisions(store)) == count
    counts = prisma(store)
    assert counts.screening.screened == count
    assert counts.screening.awaiting == 0


def test_a_worker_killed_while_screening_a_large_review_loses_nothing_and_the_run_resumes(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate_server import jobs

    _at_filter(backend)
    screener = Screener()
    client = backend.client(screener, raise_server_exceptions=False)
    sent = _lose_messages(monkeypatch)
    killed_at = PAPERS // 3 + 1  # a third of the way in

    def dies(call: int, messages: list[Any]) -> FakeTurn:
        if call == killed_at:
            raise WorkerStopped
        return _screened(messages)

    screener.answer = dies
    job_id = client.post("/projects/demo/checkpoints/filter/run", json={}).json()["job_id"]
    with pytest.raises(WorkerStopped):
        jobs.execute(sent[0])
    assert jobs.recover() == [f"demo/{job_id}"]  # the worker starts again
    failed = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert (failed["state"], failed["error"]) == ("failed", CUT_OFF)
    store = backend.open("demo")
    assert StageMachine(store).status == "failed"
    done_before = set(latest_agent_decisions(store))
    assert len(done_before) == killed_at - 1  # every paper screened before the kill is kept
    assert len(store.read("costs")) == killed_at - 1

    monkeypatch.undo()  # the worker runs the next one
    screener.answer = lambda call, messages: _screened(messages)
    job = _run_to_the_end(client)
    assert job["ok"] is True, job["reason"]
    # the later runs screened only what the first had not: one model call a paper over them all,
    # and the one that was cut off
    assert screener.calls == PAPERS + 1
    store = backend.open("demo")
    assert len(store.read("costs")) == PAPERS
    _screened_once(store, PAPERS)
    assert client.get("/projects/demo").json()["status"] == "awaiting_review"


class Provider:
    """A scripted OpenAI client: screens the paper in the prompt, or answers 429 when ``limited``
    says so for the request's number (from 1). Counts the requests and the answers it gave."""

    def __init__(self) -> None:
        self.requests = 0
        self.answers = 0
        self.answered: list[str] = []  # the paper of each answer, in order
        self.limited: Any = lambda request: False
        self.chat = self
        self.completions = self
        self._lock = threading.Lock()

    def create(self, **params: Any) -> ChatCompletion:
        with self._lock:
            self.requests += 1
            if self.limited(self.requests):
                request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
                response = httpx.Response(429, request=request)
                raise openai.RateLimitError("rate limited", response=response, body=None)
            self.answers += 1
            self.answered.append(_paper_in(params["messages"]))
        turn = _screened(params["messages"])
        answer = copy.deepcopy(SUBMIT)
        call = answer["choices"][0]["message"]["tool_calls"][0]
        call["function"]["arguments"] = json.dumps(turn.output)
        return ChatCompletion.model_validate(answer)


def _provider_client(backend: ApiBackend, provider: Provider, waits: list[float]) -> ApiClient:
    """A server whose runs call ``provider`` through the real OpenAI adapter: three retries after a
    rate limit, the waits between them recorded and not slept."""

    def runtime(name: str, tracker: CostTracker) -> OpenAIRuntime:
        return OpenAIRuntime(tracker, client=provider, max_retries=RETRIES, sleep=waits.append)

    return backend.client(runtime, raise_server_exceptions=False)


def test_rate_limits_now_and_then_are_waited_out_and_every_paper_is_screened_once(
    backend: ApiBackend,
) -> None:
    papers = LIMITED_PAPERS
    _at_filter(backend, papers)
    provider, waits = Provider(), []
    provider.limited = lambda request: request % 3 == 0  # every third request is refused
    client = _provider_client(backend, provider, waits)

    result = _run_to_the_end(client)

    assert result["ok"] is True, result["reason"]
    store = backend.open("demo")
    _screened_once(store, papers)
    assert provider.answers == papers  # no paper was asked about twice
    assert provider.requests == papers + len(waits) and len(waits) >= papers // 3
    assert set(waits) == {1.0}  # each refusal was followed by an answer: the first wait only
    assert len(store.read("costs")) == papers  # a refused request costs nothing and records none


def test_a_provider_that_stays_rate_limited_fails_the_checkpoint_and_the_next_run_resumes(
    backend: ApiBackend,
) -> None:
    papers = LIMITED_PAPERS
    _at_filter(backend, papers)
    provider, waits = Provider(), []
    # down for ten papers' worth of requests: each paper is tried twice by the stage, and each try
    # is a request and the adapter's retries of it
    lost = 10
    down_from, down_for = 41, lost * STAGE_TRIES * (RETRIES + 1)
    provider.limited = lambda request: down_from <= request < down_from + down_for
    client = _provider_client(backend, provider, waits)

    started = client.post("/projects/demo/checkpoints/filter/run", json={})
    job = _wait(client, started.json()["job_id"])

    assert job["state"] == "done"  # the job ran; the checkpoint failed, with the reason
    result = job["result"]
    assert (result["ok"], result["stop_reason"]) == (False, "unscreened"), result
    assert f"{lost} of {papers} papers have no decision" in result["reason"]
    status = client.get("/projects/demo").json()
    assert (status["status"], status["failure_reason"]) == ("failed", result["reason"])
    store = backend.open("demo")
    kept = set(latest_agent_decisions(store))
    left = {paper for paper in store.list_papers() if paper not in kept}
    assert len(left) == lost and kept == set(provider.answered)  # the others are kept
    named = re.findall(r"p\d{4}", result["reason"])  # the reason names the first of them
    assert named and set(named) <= left
    # each try waited 1, 2 and 4 seconds before giving up
    assert waits.count(2.0 ** (RETRIES - 1)) == lost * STAGE_TRIES
    asked_before = len(provider.answered)

    result = _run_to_the_end(client)  # the provider is back

    assert result["ok"] is True, result["reason"]
    # only the ten were asked about again, once each
    assert sorted(provider.answered[asked_before:]) == sorted(left)
    store = backend.open("demo")
    _screened_once(store, papers)
    assert len(store.read("costs")) == papers


def test_five_people_deciding_at_once_on_a_large_review_lose_and_repeat_nothing(
    backend: ApiBackend,
) -> None:
    _at_filter(backend)
    ids = [paper.id for paper in _library(PAPERS)]
    shared = ids[:20]  # every person decides these too, as in dual screening
    share = PAPERS // len(PEOPLE)
    clients = {}
    for person in PEOPLE:
        backend.own("demo", person, "reviewer")  # a member who may write (H12-2)
        clients[person] = backend.client(raise_server_exceptions=False, login=False)
        clients[person].log_in(person)
    backend.own("demo", "ines", "read-only")
    reading = threading.Event()
    slowest: list[float] = []
    failures: list[str] = []

    def decide(person: str) -> int:
        """Post the person's papers in pages of 50, as the Filter page does; how many rows."""
        at = PEOPLE.index(person) * share
        mine = [*shared, *(p for p in ids[at : at + share] if p not in shared)]
        try:
            for start in range(0, len(mine), 50):
                body = {"by": person, "rows": [_row(p) for p in mine[start : start + 50]]}
                response = clients[person].post("/projects/demo/decisions", json=body)
                if not response.is_success:
                    failures.append(f"{person}: {response.status_code} {response.text[:200]}")
        finally:
            connections.close_all()  # this thread's database connection
        return len(mine)

    def read() -> None:
        """A read-only member keeps the library and the project open while the others decide."""
        reader = backend.client(raise_server_exceptions=False, login=False)
        reader.log_in("ines")
        try:
            while not reading.is_set():
                began = time.monotonic()
                listed = reader.get("/projects/demo/papers")
                status = reader.get("/projects/demo")
                slowest.append(time.monotonic() - began)
                if not (listed.is_success and status.is_success):
                    failures.append(f"read: {listed.status_code} {status.status_code}")
                elif len(listed.json()["papers"]) != PAPERS:
                    failures.append(f"read: {len(listed.json()['papers'])} papers listed")
        finally:
            connections.close_all()

    store = backend.open("demo")
    before = len(store.read("decisions"))
    reader_thread = threading.Thread(target=read)
    reader_thread.start()
    try:
        with ThreadPoolExecutor(len(PEOPLE)) as pool:
            posted = dict(zip(PEOPLE, pool.map(decide, PEOPLE), strict=True))
    finally:
        reading.set()
        reader_thread.join(timeout=60)
    assert not reader_thread.is_alive(), "a read of the library hung"

    assert failures == []
    store = backend.open("demo")
    decisions = store.read("decisions")[before:]
    for person in PEOPLE:
        mine = Counter(d.paper_id for d in decisions if d.by == person)
        assert len(mine) == posted[person], person  # nothing lost
        assert set(mine.values()) == {1}, person  # nothing recorded twice
    assert len(decisions) == sum(posted.values())
    assert set(latest_human_decisions(store)) == set(ids)
    for paper in shared:  # five people's decisions on one paper are five decisions
        assert {d.by for d in decisions if d.paper_id == paper} == set(PEOPLE)
    # the library stays readable throughout. The bound is loose for a slow, shared CI runner, and
    # the time includes ``GET /projects/demo`` too; that the route reads the library once, not
    # paper by paper, is tested exactly in test_papers_route.py (#548)
    assert slowest and max(slowest) < 30, max(slowest)
