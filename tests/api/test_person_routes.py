"""The person's operations through the API (issue H5-1c)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.decisions import FILTER_AGENT
from literate.core.flow import ProjectFlow
from literate.core.models import Decision, PaperRecord
from literate.core.protocol import protocol_to_yaml
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend
from tests.ingest.pdfgen import make_pdf

HUMAN = "dana"


class Runtimes:
    def __init__(self) -> None:
        self.script: Any = lambda messages: None

    def __call__(self, name: str, tracker: CostTracker) -> Any:
        return FakeRuntime(self.script, tracker)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")


@pytest.fixture
def runtimes() -> Runtimes:
    return Runtimes()


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, runtimes: Runtimes) -> TestClient:
    return backend.client(runtimes, raise_server_exceptions=False)


def _as(client: TestClient, by: str, slug: str) -> TestClient:
    """``client``, or one logged in as ``by`` (a member of ``slug``) when ``by`` is not the test's
    person: the server records the session's user, not the ``by`` sent (H12-3)."""
    return client if by == HUMAN else client.as_user(by, slug)


def _at_upload(tmp_path: Path) -> ProjectFlow:
    return _at_upload_from(ProjectFlow.create(tmp_path, "up", "Upload", "scoping"))


def _at_upload_from(flow: ProjectFlow) -> ProjectFlow:
    from tests.stages.test_search import _protocol

    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    return flow


def test_upload_a_pdf(client: TestClient, tmp_path: Path) -> None:
    _at_upload(tmp_path)
    pdf = make_pdf([["A paper about LLM evaluation", "Long documents."]])
    response = client.put(f"/projects/up/files/paper.pdf?by={HUMAN}", content=pdf)
    assert response.status_code == 200, response.text
    body = response.json()
    (item,) = body["items"]
    assert item["ok"] and item["paper_id"].startswith("p-") and item["file"] == "paper.pdf"
    assert body["checkpoint"] == "gather.upload" and body["status"] == "awaiting_review"
    view = client.get("/projects/up/checkpoints/gather.upload").json()
    assert [p["id"] for p in view["papers"]] == [item["paper_id"]]


@pytest.mark.parametrize(
    ("name", "content", "by", "status", "message"),
    [
        ("paper.pdf", b"", HUMAN, 422, "empty"),
        ("paper.pdf", b"hello", HUMAN, 422, "not a PDF"),
        ("paper.pdf", None, "agent", 422, "human id"),
    ],
)
def test_upload_refusals_write_nothing(
    client: TestClient,
    tmp_path: Path,
    name: str,
    content: bytes | None,
    by: str,
    status: int,
    message: str,
) -> None:
    flow = _at_upload(tmp_path)
    data = content if content is not None else make_pdf([["x"]])
    response = _as(client, by, "up").put(f"/projects/up/files/{name}?by={by}", content=data)
    assert response.status_code == status and message in response.json()["detail"]
    assert flow.store.list_files() == [] and flow.store.list_papers() == []


def test_submit_the_library_uploaded_early(client: TestClient, tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "up", "Upload", "scoping")
    pdf = make_pdf([["A paper about LLM evaluation", "Long documents."]])
    early = client.put(f"/projects/up/files/paper.pdf?by={HUMAN}", content=pdf)
    assert early.status_code == 200 and early.json()["checkpoint"] == "project"
    url = "/projects/up/checkpoints/gather.upload/submit"
    refused = client.post(url, json={"by": HUMAN})
    assert refused.status_code == 409 and "submitted at gather.upload" in refused.json()["detail"]
    _at_upload_from(flow)
    agent = _as(client, "agent", "up").post(url, json={"by": "agent"})
    assert agent.status_code == 422 and "human id" in agent.json()["detail"]
    assert flow.machine.status == "not_started"
    response = client.post(url, json={"by": HUMAN})
    assert response.status_code == 200, response.text
    assert response.json() == {"summary": "1 paper in the library", "status": "awaiting_review"}


@pytest.mark.search_off
def test_submit_an_empty_library_is_refused(client: TestClient, tmp_path: Path) -> None:
    flow = _at_upload(tmp_path)
    response = client.post("/projects/up/checkpoints/gather.upload/submit", json={"by": HUMAN})
    assert response.status_code == 422 and "library is empty" in response.json()["detail"]
    assert flow.machine.status == "not_started"


def test_go_back_to_the_uploads(client: TestClient, tmp_path: Path) -> None:
    flow = _at_upload(tmp_path)
    flow.start_drafting("gather.upload", by=HUMAN)
    flow.store.write_paper(PaperRecord(id="p-1", title="A paper"))
    flow.submit("gather.upload", by=HUMAN)
    flow.approve("gather.upload", by=HUMAN)
    for body, status, message in (
        ({"by": "agent", "to": "gather.upload"}, 409, "human id"),
        ({"by": HUMAN, "to": "filter"}, 409, "not before the current checkpoint"),
        ({"by": HUMAN, "to": "nowhere"}, 409, "not a checkpoint"),
    ):
        refused = _as(client, body["by"], "up").post("/projects/up/go-back", json=body)
        assert refused.status_code == status and message in refused.json()["detail"], body
    response = client.post(
        "/projects/up/go-back", json={"by": HUMAN, "to": "gather.upload", "note": "more papers"}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"checkpoint": "gather.upload", "status": "awaiting_review"}
    # papers can be added, and the library comes back for the person's check
    more = client.put(f"/projects/up/files/more.pdf?by={HUMAN}", content=make_pdf([["More"]]))
    assert more.status_code == 200 and more.json()["status"] == "awaiting_review"


def _at_filter(tmp_path: Path) -> ProjectFlow:
    from tests.stages.test_filter import _to_filter

    flow = ProjectFlow.create(tmp_path, "filt", "Filter", "scoping")
    _to_filter(flow, start=False)
    return flow


def test_decide_confirm_and_submit(client: TestClient, tmp_path: Path) -> None:
    flow = _at_filter(tmp_path)
    flow.store.append(
        "decisions",
        Decision(
            paper_id="p-text",
            stage="filter",
            decision="exclude",
            criterion="E1",
            reason="agent",
            confidence=0.8,
            by=FILTER_AGENT,
            protocol_version=1,
        ),
    )
    decided = client.post(
        "/projects/filt/decisions",
        json={
            "by": HUMAN,
            "rows": [
                {"paper": "p-abs", "decision": "include", "criterion": "I1", "reason": "fits"}
            ],
        },
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["recorded"][0]["by"] == HUMAN
    confirmed = client.post("/projects/filt/confirmations", json={"by": HUMAN, "papers": None})
    assert confirmed.status_code == 200
    assert [d["paper_id"] for d in confirmed.json()["confirmed"]] == ["p-text"]
    submitted = client.post("/projects/filt/checkpoints/filter/submit", json={"by": HUMAN})
    assert submitted.status_code == 200 and submitted.json()["status"] == "awaiting_review"
    assert submitted.json()["summary"].startswith("filter (manual): 2 papers")


def test_person_refusals(client: TestClient, tmp_path: Path) -> None:
    flow = _at_filter(tmp_path)
    before = len(flow.store.read("decisions"))
    cases = [
        (
            "/projects/filt/decisions",
            {"by": HUMAN, "rows": [{"paper": "p-nope", "decision": "include", "reason": "r"}]},
            422,
        ),
        (
            "/projects/filt/decisions",
            {
                "by": FILTER_AGENT,
                "rows": [{"paper": "p-abs", "decision": "include", "reason": "r"}],
            },
            403,
        ),
        ("/projects/filt/confirmations", {"by": HUMAN, "papers": ["p-abs"]}, 422),
        ("/projects/filt/checkpoints/review/submit", {"by": HUMAN}, 409),
        ("/projects/filt/checkpoints/synthesis/submit", {"by": HUMAN}, 422),
        (
            "/projects/filt/answers",
            {"by": HUMAN, "rows": [{"paper": "p-abs", "question": "Q1", "found": False}]},
            409,
        ),
    ]
    for path, body, status in cases:
        response = _as(client, str(body["by"]), "filt").post(path, json=body)
        assert response.status_code == status, (path, response.text)
    assert len(flow.store.read("decisions")) == before


def test_answers_verify_note_and_export(
    client: TestClient, runtimes: Runtimes, tmp_path: Path
) -> None:
    from literate.stages.review import run_review
    from tests.stages.test_review import _output, _to_review

    flow = ProjectFlow.create(tmp_path, "rev", "Review", "scoping")
    _to_review(flow, start=False, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    run_review(flow, FakeRuntime(lambda m: FakeTurn.final(_output()), tracker), tracker)
    answered = client.post(
        "/projects/rev/answers",
        json={
            "by": HUMAN,
            "rows": [
                {
                    "paper": "p-long",
                    "question": "Q1",
                    "answer": "LongBench",
                    "quote": "We introduce LongBench",
                    "page": 1,
                }
            ],
        },
    )
    assert answered.status_code == 200 and answered.json()["recorded"][0]["quote_check"] == "exact"
    verified = client.post(
        "/projects/rev/answers/verify", json={"by": HUMAN, "paper": "p-two", "question": "Q2"}
    )
    assert verified.status_code == 200 and verified.json()["recorded"]["verified_by"] == HUMAN
    noted = client.put("/projects/rev/notes/p-two", json={"by": HUMAN, "text": "Check table 3"})
    assert noted.status_code == 200 and flow.store.read_note("p-two") == "Check table 3\n"
    read = client.get("/projects/rev/notes/p-two")
    assert read.json() == {"paper_id": "p-two", "text": "Check table 3\n"}
    assert client.get("/projects/rev/notes/p-long").json() == {"paper_id": "p-long", "text": None}
    assert client.get("/projects/rev/notes/p-nope").status_code == 404
    bad = client.put("/projects/rev/notes/p-nope", json={"by": HUMAN, "text": "x"})
    assert bad.status_code == 422
    exported = client.post("/projects/rev/export")
    assert exported.status_code == 200
    assert exported.json()["files"][0] == "reports/prisma.json"
    assert exported.json()["prisma"]["inclusion"]["included"] == 2


def test_writes_wait_for_a_running_job(
    client: TestClient, runtimes: Runtimes, tmp_path: Path
) -> None:
    from tests.stages.test_filter import _output, label_sample

    flow = _at_filter(tmp_path)
    label_sample(flow)
    started, release = threading.Event(), threading.Event()

    def blocking(messages: list[Any]) -> FakeTurn:
        started.set()
        assert release.wait(5)
        return FakeTurn.final(_output())

    runtimes.script = blocking
    job_id = client.post("/projects/filt/checkpoints/filter/run", json={}).json()["job_id"]
    assert started.wait(5)
    try:  # on Django the test may stop at an unported route: the job must still end
        # reads take no lock: a note is read while a job runs
        assert client.get("/projects/filt/notes/p-abs").json()["text"] is None
        for method, path, body in (
            (
                "post",
                "/projects/filt/decisions",
                {"by": HUMAN, "rows": [{"paper": "p-abs", "decision": "include", "reason": "r"}]},
            ),
            ("post", "/projects/filt/confirmations", {"by": HUMAN}),
            ("put", "/projects/filt/notes/p-abs", {"by": HUMAN, "text": "x"}),
            ("post", "/projects/filt/checkpoints/filter/submit", {"by": HUMAN}),
            (
                "post",
                "/projects/filt/answers",
                {"by": HUMAN, "rows": [{"paper": "p-abs", "question": "Q1", "found": False}]},
            ),
            (
                "post",
                "/projects/filt/answers/verify",
                {"by": HUMAN, "paper": "p-abs", "question": "Q1"},
            ),
            ("post", "/projects/filt/export", None),
        ):
            response = getattr(client, method)(path, json=body)
            assert response.status_code == 409, path
        uploaded = client.put(
            f"/projects/filt/files/late.pdf?by={HUMAN}", content=make_pdf([["x"]])
        )
        assert uploaded.status_code == 409
    finally:
        release.set()
    for _ in range(500):
        if client.get(f"/projects/filt/jobs/{job_id}").json()["state"] != "running":
            break
        time.sleep(0.01)
    assert client.get(f"/projects/filt/jobs/{job_id}").json()["state"] == "done"


def test_more_refusals(client: TestClient, tmp_path: Path) -> None:
    from literate.stages.review import run_review
    from tests.stages.test_review import _output, _to_review

    flow = ProjectFlow.create(tmp_path, "rev", "Review", "scoping")
    _to_review(flow, start=False, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    run_review(flow, FakeRuntime(lambda m: FakeTurn.final(_output()), tracker), tracker)
    before = len(flow.store.read("answers"))
    for path, body in (
        (
            "/projects/rev/answers",
            {"by": HUMAN, "rows": [{"paper": "p-long", "question": "Q9", "found": False}]},
        ),
        (
            "/projects/rev/answers",
            {"by": "review-agent", "rows": [{"paper": "p-long", "question": "Q1", "found": False}]},
        ),
        ("/projects/rev/answers/verify", {"by": HUMAN, "paper": "p-long", "question": "Q9"}),
    ):
        response = _as(client, str(body["by"]), "rev").post(path, json=body)
        agent = body["by"] == "review-agent"  # an account named like an agent: 403 (actor)
        assert response.status_code == (403 if agent else 422), (path, response.text)
    assert len(flow.store.read("answers")) == before


def test_a_nul_in_an_answer_or_a_note_writes_nothing(client: TestClient, tmp_path: Path) -> None:
    from literate.stages.review import run_review
    from tests.stages.test_review import _output, _to_review

    flow = ProjectFlow.create(tmp_path, "rev", "Review", "scoping")
    _to_review(flow, start=False, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    run_review(flow, FakeRuntime(lambda m: FakeTurn.final(_output()), tracker), tracker)
    answers, events = len(flow.store.read("answers")), len(flow.store.read("events"))
    good = {"paper": "p-long", "question": "Q1", "found": False}
    batch = client.post(
        "/projects/rev/answers",
        json={"by": HUMAN, "rows": [good, {**good, "question": "Q2", "answer": "a\x00b"}]},
    )
    assert batch.status_code == 422 and "NUL" in batch.json()["detail"]
    noted = client.put("/projects/rev/notes/p-two", json={"by": HUMAN, "text": "x\x00y"})
    assert noted.status_code == 422 and "NUL" in noted.json()["detail"]
    assert len(flow.store.read("answers")) == answers  # not even the batch's first row
    assert len(flow.store.read("events")) == events
    assert flow.store.read_note("p-two") is None


def test_upload_name_clash_and_size(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.api import gather as api

    flow = _at_upload(tmp_path)
    flow.store.add_file("paper.pdf", make_pdf([["the first"]]))
    clash = client.put(f"/projects/up/files/paper.pdf?by={HUMAN}", content=make_pdf([["another"]]))
    assert clash.status_code == 422 and "already holds a different file" in clash.json()["detail"]
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 100)
    big = client.put(f"/projects/up/files/big.pdf?by={HUMAN}", content=b"%PDF" + b"x" * 200)
    assert big.status_code == 422 and "larger than" in big.json()["detail"]
    assert flow.store.list_files() == ["paper.pdf"]


def test_an_upload_larger_than_djangos_memory_limit_is_accepted(
    backend: ApiBackend, client: TestClient, tmp_path: Path
) -> None:
    """A PDF over Django's ``DATA_UPLOAD_MAX_MEMORY_SIZE`` is read from the stream (the
    body is never read through ``request.body``). The setting is lowered to 1 MiB
    here, so the test still fails if the route goes back to ``request.body``."""
    _at_upload(tmp_path)
    pdf = make_pdf([["A long paper", "Its text."]])
    big = pdf + b"\n%" + b"x" * (3 * 1024 * 1024) + b"\n"  # a comment after %%EOF: still a PDF
    from django.test import override_settings

    with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=1024 * 1024):
        response = client.put(f"/projects/up/files/big.pdf?by={HUMAN}", content=big)
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert item["file"] == "big.pdf"
    assert client.get("/projects/up/papers").json()["papers"]


def test_the_chunked_cap_refuses_a_body_without_a_length(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.api import gather as api

    flow = _at_upload(tmp_path)
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 100)

    def chunks() -> Any:  # a generator body is sent without a Content-Length
        yield b"%PDF"
        for _ in range(10):
            yield b"x" * 50

    big = client.put(f"/projects/up/files/big.pdf?by={HUMAN}", content=chunks())
    assert big.status_code == 422 and "larger than" in big.json()["detail"]
    assert flow.store.list_files() == []


def test_merges_route_retries_a_failed_merge(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.store_api import Store
    from tests.stages import test_search as search

    flow = ProjectFlow.create(tmp_path, "merge", "Merge", "scoping")
    search._to_gather_search(flow, search.SEEDS)
    search._planned(flow, CostTracker(flow.store, budget_usd=5.0))
    flow.approve_queries(by=HUMAN)
    search.run_searches(flow, search.Provider())

    def full_disk(self: Store, record: PaperRecord) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(type(flow.store), "write_paper", full_disk)
    flow.approve("gather.search", by=HUMAN)
    monkeypatch.undo()
    assert client.get("/projects/merge").json()["failed_merges"] == ["plan_version 1"]
    by_agent = _as(client, "search-agent", "merge").post(
        "/projects/merge/merges", json={"by": "search-agent"}
    )
    assert by_agent.status_code == 403 and client.get("/projects/merge").json()["failed_merges"]
    retried = client.post("/projects/merge/merges", json={"by": HUMAN})
    assert retried.status_code == 200, retried.text
    assert retried.json() == {"merges": [{"key": "plan_version", "version": 1, "merged": True}]}
    assert client.get("/projects/merge").json()["failed_merges"] == []
    assert client.post("/projects/merge/merges", json={"by": HUMAN}).json() == {"merges": []}


def test_screening_notes_and_guide_routes(client: TestClient, tmp_path: Path) -> None:
    _at_filter(tmp_path)
    decided = client.post(
        "/projects/filt/decisions",
        json={
            "by": HUMAN,
            "rows": [
                {
                    "paper": "p-abs",
                    "decision": "include",
                    "criterion": "I1",
                    "reason": "fits",
                    "note": "a benchmark, so in",
                },
                {"paper": "p-abs", "decision": "include", "criterion": "I1", "reason": "again"},
            ],
        },
    )
    assert decided.status_code == 200, decided.text
    recorded = decided.json()["recorded"]
    assert [r["note"] for r in recorded] == ["a benchmark, so in", None]  # each row its own
    noted = client.post("/projects/filt/screening/notes", json={"by": HUMAN, "text": "No surveys."})
    assert noted.status_code == 200 and noted.json()["note"]["text"] == "No surveys."
    notes = client.get("/projects/filt/screening/notes").json()["notes"]
    assert [(n["text"], n["by"]) for n in notes] == [("No surveys.", HUMAN)]

    assert client.get("/projects/filt/screening/guide").json() == {"adopted": None, "versions": []}
    rules = [{"criterion": "I1", "text": "Benchmarks count.", "from_papers": ["p-abs"]}]
    put = client.put("/projects/filt/screening/guide", json={"by": HUMAN, "rules": rules})
    assert put.status_code == 200, put.text
    assert put.json()["version"] == 1 and put.json()["rules"][0]["id"] == "G1"
    client.put("/projects/filt/screening/guide", json={"by": HUMAN, "rules": []})
    got = client.get("/projects/filt/screening/guide").json()
    assert got["versions"] == [1, 2] and got["adopted"]["version"] == 2
    adopted = client.post("/projects/filt/screening/guide/adopt", json={"by": HUMAN, "version": 1})
    assert adopted.status_code == 200 and adopted.json()["rules"][0]["text"] == "Benchmarks count."
    assert client.get("/projects/filt/screening/guide").json()["adopted"]["version"] == 1
    one = client.get("/projects/filt/screening/guide/1").json()
    assert one["version"] == 1 and "Benchmarks count." in one["yaml"]


def test_screening_guide_refusals(client: TestClient, tmp_path: Path) -> None:
    _at_filter(tmp_path)
    bad_rule = [{"criterion": "Z9", "text": "x"}]
    cases = [
        ("put", "/projects/filt/screening/guide", {"by": HUMAN, "rules": bad_rule}, 422),
        ("put", "/projects/filt/screening/guide", {"by": "filter-agent", "rules": []}, 403),
        ("post", "/projects/filt/screening/guide/adopt", {"by": HUMAN, "version": 3}, 404),
        ("post", "/projects/filt/screening/notes", {"by": HUMAN, "text": "  "}, 422),
        (
            "post",
            "/projects/filt/decisions",
            {
                "by": HUMAN,
                "rows": [
                    {"paper": "p-abs", "decision": "include", "reason": "r", "note": "x" * 2001}
                ],
            },
            422,
        ),
    ]
    for method, url, body, status in cases:
        response = getattr(_as(client, str(body["by"]), "filt"), method)(url, json=body)
        assert response.status_code == status, (url, response.text)
    assert client.get("/projects/filt/screening/guide/9").status_code == 404
    client.put("/projects/filt/screening/guide", json={"by": HUMAN, "rules": []})
    # a person's id is checked before the version: an agent is refused, not told it is missing
    agent = _as(client, "x-agent", "filt").post(
        "/projects/filt/screening/guide/adopt", json={"by": "x-agent", "version": 9}
    )
    assert agent.status_code == 403
    early = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    assert early.store.slug == "early"
    for method, url, body in [
        ("post", "/projects/early/screening/notes", {"by": HUMAN, "text": "hi"}),
        ("put", "/projects/early/screening/guide", {"by": HUMAN, "rules": []}),
        ("post", "/projects/early/screening/guide/adopt", {"by": HUMAN, "version": 1}),
    ]:
        response = getattr(client, method)(url, json=body)
        assert response.status_code == 409, (url, response.text)


def test_adopting_a_guide_for_changed_criteria_is_refused(
    client: TestClient, tmp_path: Path
) -> None:
    from literate.core.protocol import Criterion
    from tests.stages.test_filter import PROTOCOL

    flow = _at_filter(tmp_path)
    client.put("/projects/filt/screening/guide", json={"by": HUMAN, "rules": []})
    amended = PROTOCOL.model_copy(update={"exclusion": (Criterion(id="E1", text="Other"),)})
    flow.store.write_version("protocol", protocol_to_yaml(amended))
    flow.store.update_meta(protocol_version=2)
    response = client.post("/projects/filt/screening/guide/adopt", json={"by": HUMAN, "version": 1})
    assert response.status_code == 422 and "criteria have changed" in response.text
    assert client.get("/projects/filt/screening/guide").json()["adopted"] is None


def test_the_upload_passes_the_servers_after_job_hook(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Django the hook closes the ingest worker's connection (#489 R2-2)."""
    from literate.api import gather

    client = backend.client()
    _at_upload(tmp_path)
    calls: list[str] = []
    hook = client.context.projects.after_job

    def counting() -> None:
        calls.append("after")
        if hook is not None:
            hook()

    monkeypatch.setattr(client.context.projects, "_after_job", counting)
    seen: list[object] = []
    upload_data = gather.upload_data

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("after_job"))
        return upload_data(*args, **kwargs)

    monkeypatch.setattr(gather, "upload_data", spy)
    pdf = make_pdf([["A paper about hooks"]])
    response = client.put(f"/projects/up/files/paper.pdf?by={HUMAN}", content=pdf)
    assert response.status_code == 200, response.text
    assert seen == [counting] and calls == ["after"]


def test_status_lists_a_change_of_the_model_behind_a_name(
    backend: ApiBackend, client: TestClient
) -> None:
    # H13-12
    from literate.core.models import CostRecord

    flow = backend.create("moved", "Moved")
    assert client.get("/projects/moved").json()["model_changes"] == []
    for model in ("gpt-4o-mini-2024-07-18", "gpt-4o-mini-2026-01-01"):
        flow.store.append(
            "costs",
            CostRecord(
                runtime="openai",
                model=model,
                requested_model="gpt-4o-mini",
                tokens_in=1,
                tokens_out=1,
                usd=0.0,
                stage="filter",
                prompt_hash="h",
            ),
        )
    [change] = client.get("/projects/moved").json()["model_changes"]
    assert change["name"] == "gpt-4o-mini" and change["after"] == "gpt-4o-mini-2026-01-01"
    assert change["calls_before"] == 1 and "changed from" in change["message"]
