"""The scoping API (issue H1-4a): same facts as the CLI, the approval rule, SSE events."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.api.projects import event_stream as _event_stream
from literate.api.projects import status_view
from literate.cli import main
from literate.core.flow import ProjectFlow
from literate.core.machine import AUTO_APPROVE_ENV
from literate.core.models import ChatMessage, Event, PageText, PaperRecord
from literate.core.store import ProjectStore
from tests.api.backends import TEST_USER, ApiBackend

HUMAN = "dana"
PROTOCOL = "review_question: Why\nquestions:\n- {id: Q1, text: How}\n"


@pytest.fixture(autouse=True)
def _no_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path) -> TestClient:
    return backend.client()


def _new(client: TestClient, slug: str = "demo") -> dict[str, Any]:
    response = client.post(
        "/projects", json={"slug": slug, "name": "Demo", "review_type": "scoping"}
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def _cli_json(backend: ApiBackend, capsys: pytest.CaptureFixture[str], *args: str) -> Any:
    """The CLI's ``--json`` answer, the CLI reading the backend's store (Postgres on Django)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("literate.cli.ProjectStore", backend.store_type)
        assert main(["--projects-dir", str(backend.root), "--json", *args]) == 0
    return json.loads(capsys.readouterr().out)


# ---- same facts as the CLI -----------------------------------------------------------------------


def test_create_list_status_show_match_the_cli(
    backend: ApiBackend,
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    created = _new(client)
    assert created["checkpoint"] == "project" and created["status"] == "awaiting_review"
    assert client.get("/projects").json() == {"projects": ["demo"], "attempt_of": {}}
    status = client.get("/projects/demo").json()
    assert status.pop("role") == "owner"  # the caller's role, which the CLI has not (H12-2b)
    assert status.pop("attempt_of") is None  # the server's attempts (H13-4a); the CLI has none
    assert status == {**_cli_json(backend, capsys, "status", "demo"), "job": None}
    for checkpoint in ("project", "scoping"):
        api = client.get(f"/projects/demo/checkpoints/{checkpoint}").json()
        assert api == _cli_json(backend, capsys, "show", "demo", checkpoint), checkpoint
    backend.open("demo").write_version("protocol", PROTOCOL)
    api = client.get("/projects/demo/checkpoints/scoping").json()
    assert api == _cli_json(backend, capsys, "show", "demo", "scoping")
    assert api["text"] == PROTOCOL and api["version"] == 1


def test_errors(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/projects/ghost").status_code == 404
    not_json = client.post(
        "/projects", content=b'{"slug": "x",', headers={"Content-Type": "application/json"}
    )
    assert not_json.status_code == 422 and not_json.json()["detail"]
    assert "ghost" in client.get("/projects/ghost").json()["detail"]
    _new(client)
    again = client.post("/projects", json={"slug": "demo", "name": "D", "review_type": "scoping"})
    assert again.status_code == 409
    bad = client.post("/projects", json={"slug": "Bad Slug", "name": "D", "review_type": "scoping"})
    assert bad.status_code == 422
    unknown = client.post("/projects", json={"slug": "x", "name": "D", "review_type": "umbrella"})
    assert unknown.status_code == 422
    blank = client.post("/projects", json={"slug": "y", "name": " ", "review_type": "scoping"})
    assert blank.status_code == 422
    assert client.get("/projects").json() == {
        "projects": ["demo"],
        "attempt_of": {},
    }  # nothing made for x or y
    assert client.get("/projects/demo/checkpoints/nope").status_code == 422
    assert client.get("/projects/demo/checkpoints/done").status_code == 422


# ---- only a person advances a stage --------------------------------------------------------------


@pytest.mark.parametrize("by", ["", "agent", "system", " agent ", "auto"])
def test_approve_needs_a_person(
    backend: ApiBackend, client: TestClient, tmp_path: Path, by: str
) -> None:
    _new(client)
    events = len(backend.open("demo").read("events"))
    as_by = client.as_user(by, "demo")
    response = as_by.post("/projects/demo/checkpoints/project/approve", json={"by": by})
    assert response.status_code == 409 and response.json()["detail"]
    assert len(backend.open("demo").read("events")) == events
    assert client.post("/projects/demo/checkpoints/project/approve", json={}).status_code == 422


def test_auto_only_with_the_eval_flag(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _new(client)
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    response = client.as_user("auto", "demo").post(
        "/projects/demo/checkpoints/project/approve", json={"by": "auto"}
    )
    assert response.status_code == 200 and response.json()["checkpoint"] == "scoping"


def test_approve_send_back_edit(backend: ApiBackend, client: TestClient, tmp_path: Path) -> None:
    _new(client)
    approved = client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
    assert approved.json() == {
        "approved": "project",
        "checkpoint": "scoping",
        "status": "not_started",
        "done": False,
        "brief_version": 2,
    }
    # wrong status: nothing to approve or send back yet
    assert (
        client.post("/projects/demo/checkpoints/scoping/approve", json={"by": HUMAN}).status_code
        == 409
    )
    store = backend.open("demo")
    store.write_version("protocol", PROTOCOL)
    flow = ProjectFlow(store)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.submit("scoping", by="scoping-agent")
    edit = client.put(
        "/projects/demo/checkpoints/scoping/protocol",
        json={"by": HUMAN, "text": "review_question: Mine\nquestions:\n- {id: Q1, text: Only}\n"},
    )
    assert edit.json() == {"edited": "scoping", "protocol_version": 2, "status": "awaiting_review"}
    invalid = client.put(
        "/projects/demo/checkpoints/scoping/protocol",
        json={"by": HUMAN, "text": "review_question: x\nquestions: []\n"},
    )
    assert invalid.status_code == 422 and "invalid protocol" in invalid.json()["detail"]
    by_agent = client.as_user("agent", "demo").put(
        "/projects/demo/checkpoints/scoping/protocol", json={"by": "agent", "text": PROTOCOL}
    )
    assert by_agent.status_code == 409
    blank_note = client.post(
        "/projects/demo/checkpoints/scoping/send-back", json={"by": HUMAN, "note": " "}
    )
    assert blank_note.status_code == 422
    sent = client.post(
        "/projects/demo/checkpoints/scoping/send-back", json={"by": HUMAN, "note": "add cost"}
    )
    assert sent.json()["status"] == "sent_back" and sent.json()["note"] == "add cost"
    assert backend.open("demo").list_versions("protocol") == [1, 2]


def test_the_person_writes_the_protocol_without_the_agent(client: TestClient) -> None:
    _new(client)
    client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
    written = client.put(
        "/projects/demo/checkpoints/scoping/protocol", json={"by": HUMAN, "text": PROTOCOL}
    )
    assert written.json() == {
        "edited": "scoping",
        "protocol_version": 1,
        "status": "awaiting_review",
    }
    draft = client.get("/projects/demo/checkpoints/scoping").json()
    assert draft["version"] == 1 and "review_question: Why" in draft["text"]


@pytest.mark.postgres
def test_no_route_lets_an_agent_advance() -> None:
    """Only approve moves a stage; every other route is a read, a send-back or an edit."""
    from tests.api.test_route_table import _server_routes

    routes = set(_server_routes())
    writes = {(m, p) for m, p in routes if m in {"POST", "PUT", "PATCH", "DELETE"}}
    assert writes == {
        ("POST", "/auth/login"),  # a session; no project is touched (H12-1)
        ("POST", "/auth/logout"),
        ("POST", "/feedback"),  # a comment for the admins; no project is touched (H12-5b)
        # a person's own model connections; no project is touched (H13-6a)
        ("POST", "/connections"),
        ("PUT", "/connections/{connection_id}"),
        ("DELETE", "/connections/{connection_id}"),
        ("PUT", "/projects/{slug}/members/{username}"),  # who is on it; no stage moves (H12-2b)
        ("DELETE", "/projects/{slug}/members/{username}"),
        ("POST", "/projects"),
        # a new project copied from this one; this one and its stage are not changed (H13-4a)
        ("POST", "/projects/{slug}/attempts"),
        ("POST", "/projects/{slug}/checkpoints/{checkpoint}/approve"),
        ("POST", "/projects/{slug}/checkpoints/{checkpoint}/send-back"),
        ("PUT", "/projects/{slug}/checkpoints/scoping/protocol"),
        ("POST", "/projects/{slug}/checkpoints/scoping/run"),  # drafts; never approves (H1-4b)
        # query help: a plan version and an event, never a transition (#960, #961)
        ("POST", "/projects/{slug}/query-help/run"),
        ("PUT", "/projects/{slug}/query-help"),
        # a trial of the draft's criteria: an event, no decision, no transition (H7-2a)
        ("POST", "/projects/{slug}/checkpoints/scoping/criteria-trial"),
        # a guide version by guide-agent, never adopted: only a person adopts (H3-4b)
        ("POST", "/projects/{slug}/screening/guide/draft"),
        # a learning round: an event choosing papers to label, no decision (H3-5b)
        ("POST", "/projects/{slug}/screening/rounds"),
        # a person's reason to go ahead after a failed blind check; refused for an agent (H3-6)
        ("POST", "/projects/{slug}/screening/check/accept"),
        # a person draws a sample of the agent's excludes to check: an event, no decision (H13-9)
        ("POST", "/projects/{slug}/screening/miss-rate"),
        # re-screens the agent's own stale decisions and submits; never approves (H3-7)
        ("POST", "/projects/{slug}/screening/rescreen"),
        # a model check: an event, no decision, no transition (H13-6b)
        ("POST", "/projects/{slug}/screening/model-check"),
        # the gap agent's reading of the library, and a person's accept or dismiss of a gap:
        # a document and events, no stage moves (H13-2)
        ("POST", "/projects/{slug}/gaps/run"),
        ("POST", "/projects/{slug}/gaps/decide"),
        ("POST", "/projects/{slug}/chat"),  # proposes only (H1-4b)
        ("POST", "/projects/{slug}/checkpoints/{checkpoint}/run"),  # drafts, submits (H5-1b)
        # a person's reopen: back to drafting, never forward (H2-4c, H5-1b)
        ("POST", "/projects/{slug}/checkpoints/gather.search/approve-queries"),
        ("PUT", "/projects/{slug}/checkpoints/gather.search/plan"),  # a new plan version; no move
        ("POST", "/projects/{slug}/go-back"),  # a person's move back; never forward (H2-15a)
        # a person's records; none moves a stage (H5-1c)
        ("PUT", "/projects/{slug}/files/{name}"),  # upload; drafts and submits gather.upload
        ("POST", "/projects/{slug}/decisions"),
        ("POST", "/projects/{slug}/confirmations"),
        ("POST", "/projects/{slug}/checkpoints/{checkpoint}/submit"),  # submits, never approves
        ("POST", "/projects/{slug}/answers"),
        ("POST", "/projects/{slug}/answers/verify"),
        ("PUT", "/projects/{slug}/notes/{paper}"),
        ("PUT", "/projects/{slug}/papers/{paper_id}/abstract"),  # the paper's record (H9-1a)
        ("POST", "/projects/{slug}/export"),
        ("POST", "/projects/{slug}/merges"),  # a person's retry; no stage moves
        ("PUT", "/projects/{slug}/config"),  # the review's model and databases
        ("POST", "/config/connectors/check"),  # a read of the databases; nothing is written
        ("POST", "/config/llm/check"),  # a read of the LLM provider; nothing is written
        ("POST", "/projects/{slug}/checkpoints/scoping/explore"),  # advice; never drafts (H1-6)
        ("POST", "/projects/{slug}/checkpoints/scoping/directions/{direction}/draft"),  # drafts
        ("POST", "/projects/{slug}/checkpoints/scoping/suggestions/{suggestion}/accept"),  # edit
        ("PUT", "/projects/{slug}/attachments/{name}"),  # the person's documents (H1-7a)
        ("DELETE", "/projects/{slug}/attachments/{name}"),  # withdrawn, never deleted
        ("POST", "/projects/{slug}/checkpoints/scoping/talk"),  # interview; no stage moves
        # the interview's opening question, posted once; no stage moves (H9-1d1)
        ("POST", "/projects/{slug}/checkpoints/scoping/open"),
        # the person's yes to the agent's restatement: the held question is posted (H9-1d2)
        ("POST", "/projects/{slug}/checkpoints/scoping/confirm"),
        # the person's own edit of a line of the interview's summary (H9-1d4)
        ("PUT", "/projects/{slug}/checkpoints/scoping/understanding"),
        ("POST", "/projects/{slug}/checkpoints/scoping/revise"),  # send-back, then a draft
        # a person's new protocol version; may move back to an approved stage, never forward
        ("POST", "/projects/{slug}/protocol/amendments"),
        # the person's screening notes and guide; none moves a stage (H3-4a)
        ("POST", "/projects/{slug}/screening/notes"),
        ("PUT", "/projects/{slug}/screening/guide"),
        ("POST", "/projects/{slug}/screening/guide/adopt"),
        # the systematic review's tracks (H8): imports, full text, two reviewers, appraisal, the
        # synthesis plan and certainty, reporting; a person's records or an agent's drafts, none
        # approves a checkpoint (the plan's approval is the person's, recorded with their id)
        ("POST", "/projects/{slug}/imports"),
        ("POST", "/projects/{slug}/fulltext/run"),
        ("POST", "/projects/{slug}/fulltext/decisions"),
        ("POST", "/projects/{slug}/fulltext/confirmations"),
        ("POST", "/projects/{slug}/fulltext/retrievals"),
        ("POST", "/projects/{slug}/fulltext/studies"),
        ("POST", "/projects/{slug}/fulltext/studies/unlink"),
        ("POST", "/projects/{slug}/dual/adjudications"),
        ("POST", "/projects/{slug}/appraisal/run"),
        ("POST", "/projects/{slug}/appraisal/confirm"),
        ("POST", "/projects/{slug}/appraisal/confirm-study"),
        ("POST", "/projects/{slug}/appraisal/override"),
        ("POST", "/projects/{slug}/appraisal/design"),
        ("POST", "/projects/{slug}/synthesis-plan/run"),
        ("PUT", "/projects/{slug}/synthesis-plan"),
        ("POST", "/projects/{slug}/synthesis-plan/approve"),
        ("POST", "/projects/{slug}/certainty/run"),
        ("POST", "/projects/{slug}/certainty/override"),
        ("PUT", "/projects/{slug}/reporting"),
    }


# ---- chat history and events ---------------------------------------------------------------------


def test_chat_history(backend: ApiBackend, client: TestClient, tmp_path: Path) -> None:
    _new(client)
    store = backend.open("demo")
    for n in range(3):
        store.append("chat", ChatMessage(role="user", text=f"m{n}"))
    assert [m["text"] for m in client.get("/projects/demo/chat").json()["messages"]] == [
        "m0",
        "m1",
        "m2",
    ]
    assert [m["text"] for m in client.get("/projects/demo/chat?limit=2").json()["messages"]] == [
        "m1",
        "m2",
    ]
    assert client.get("/projects/demo/chat?limit=0").status_code == 422


def _parse_sse(text: str) -> list[dict[str, Any]]:
    messages = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        messages.append({"id": int(fields["id"]), "event": fields["event"], "data": fields["data"]})
    return messages


def test_events_replay_and_resume(backend: ApiBackend, client: TestClient, tmp_path: Path) -> None:
    _new(client)
    client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
    response = client.get("/projects/demo/events?follow=false")
    assert response.headers["content-type"].startswith("text/event-stream")
    messages = _parse_sse(response.text)
    stored = backend.open("demo").read_events_since(0)
    lines = [json.dumps(event.model_dump(mode="json"), sort_keys=True) for _, event in stored]
    assert [m["id"] for m in messages] == list(range(1, len(lines) + 1))
    assert [m["data"] for m in messages] == lines
    assert [m["event"] for m in messages][:3] == [
        "stage.start_drafting",
        "stage.submit",
        "stage.approve",
    ]
    resumed = _parse_sse(client.get("/projects/demo/events?follow=false&after=2").text)
    assert [m["id"] for m in resumed] == list(range(3, len(lines) + 1))
    by_header = client.get(
        "/projects/demo/events?follow=false", headers={"Last-Event-ID": str(len(lines) - 1)}
    )
    assert [m["id"] for m in _parse_sse(by_header.text)] == [len(lines)]
    assert client.get("/projects/ghost/events?follow=false").status_code == 404


def _events_log(tmp_path: Path, text: str) -> tuple[ProjectStore, Path]:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    path = tmp_path / "demo" / "events.jsonl"
    path.write_text(text)
    return store, path


def test_event_stream_follows_new_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """New lines appear after the existing ones; a half-written line waits for its newline."""
    monkeypatch.setattr("literate.api.projects.POLL_SECONDS", 0.01)
    store, path = _events_log(tmp_path, '{"kind": "a"}\n{"kind": "b"')  # b is still being written

    async def collect() -> list[str]:
        stream = _event_stream(store, 0, follow=True)
        out = [await anext(stream)]
        with path.open("a") as handle:
            handle.write('}\n{"kind": "c"}\n')
        out.append(await anext(stream))
        out.append(await anext(stream))
        await stream.aclose()
        return out

    got = asyncio.run(collect())
    assert [chunk.split("\n")[1] for chunk in got] == ["event: a", "event: b", "event: c"]
    assert got[1].startswith("id: 2\n")


def test_event_stream_passes_over_a_bad_line_and_keeps_the_numbers(tmp_path: Path) -> None:
    """A blank line or a record that is not an event keeps its number but is not sent (#475)."""
    store, _ = _events_log(tmp_path, '{"kind": "a"}\n\n{"not": "an event"}\nnot json\n')
    store.append("events", Event(kind="b"))
    sent = _parse_sse("".join(asyncio.run(_drain(_event_stream(store, 0, follow=False)))))
    assert [(m["id"], m["event"]) for m in sent] == [(1, "a"), (5, "b")]
    assert sent[1]["data"] == (tmp_path / "demo" / "events.jsonl").read_text().splitlines()[4]


def test_quiet_stream_sends_a_ping_without_an_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A followed stream with nothing new pings, so the UI can tell live from dead."""
    monkeypatch.setattr("literate.api.projects.POLL_SECONDS", 0.01)
    monkeypatch.setattr("literate.api.projects.HEARTBEAT_SECONDS", 0.03)
    store, path = _events_log(tmp_path, '{"kind": "a"}\n')

    async def collect() -> list[str]:
        stream = _event_stream(store, 0, follow=True)
        out = [await anext(stream), await anext(stream)]
        with path.open("a") as handle:
            handle.write('{"kind": "b"}\n')
        out.append(await anext(stream))
        await stream.aclose()
        return out

    first, ping, after = asyncio.run(collect())
    assert first.startswith("id: 1\nevent: a\n")
    assert ping == "event: ping\ndata: \n\n"  # no id line: Last-Event-ID stays at the last record
    assert after.startswith("id: 2\nevent: b\n")
    replay = asyncio.run(_drain(_event_stream(store, 0, follow=False)))
    assert not any(chunk.startswith("event: ping") for chunk in replay)


async def _drain(stream: Any) -> list[str]:
    return [chunk async for chunk in stream]


def test_concurrent_approvals_are_decided_one_at_a_time(
    backend: ApiBackend, client: TestClient, tmp_path: Path
) -> None:
    _new(client)
    barrier = threading.Barrier(4)
    codes: list[int] = []

    def approve() -> None:
        barrier.wait()
        response = client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
        codes.append(response.status_code)

    threads = [threading.Thread(target=approve) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(codes) == [200, 409, 409, 409]
    events = backend.open("demo").read("events")
    assert len([e for e in events if e.kind == "stage.approve"]) == 1
    assert backend.open("demo").list_versions("brief") == [1, 2]


def test_half_written_multibyte_character_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("literate.api.projects.POLL_SECONDS", 0.01)
    line = '{"kind": "chat", "data": {"text": "caf\u00e9"}}\n'.encode()
    split = line.index(b"\xc3") + 1  # stop inside the two-byte "\u00e9"
    store, path = _events_log(tmp_path, "")
    path.write_bytes(b"\n" + line[:split])

    async def collect() -> str:
        stream = _event_stream(store, 0, follow=True)
        task = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        assert not task.done()  # nothing sent for the half-written line
        with path.open("ab") as handle:
            handle.write(line[split:])
        chunk = await task
        await stream.aclose()
        return chunk

    chunk = asyncio.run(collect())
    assert chunk.startswith("id: 2\n")  # the blank first line keeps its number
    assert json.loads(_parse_sse(chunk)[0]["data"])["data"] == {"text": "caf\u00e9"}


def test_a_stale_read_cannot_undo_an_approval(
    backend: ApiBackend, client: TestClient, tmp_path: Path
) -> None:
    """A store opened before an approval repairs the stage without writing old fields back."""
    _new(client)
    client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
    store = backend.open("demo")
    store.write_version("protocol", PROTOCOL)
    flow = ProjectFlow(store)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.submit("scoping", by="scoping-agent")
    stale = backend.open("demo")  # a read that opened the project now ...
    assert stale.meta.protocol_version == 0
    approved = client.post("/projects/demo/checkpoints/scoping/approve", json={"by": HUMAN})
    assert approved.status_code == 200  # ... while the approval ran
    view = status_view(stale)  # its machine sees the log ahead of its copy and repairs the stage
    assert view["checkpoint"] == "gather.upload"
    fresh = backend.open("demo")
    assert fresh.meta.protocol_version == 1 and fresh.meta.current_stage == "gather.upload"


def test_bad_last_event_id_replays_everything(client: TestClient) -> None:
    _new(client)
    for header in ("\u00b2".encode(), b"abc", b"-3"):  # "\u00b2".isdigit() is True
        response = client.get(
            "/projects/demo/events?follow=false", headers={"Last-Event-ID": header}
        )
        assert response.status_code == 200 and _parse_sse(response.text)[0]["id"] == 1, header


def test_no_lock_for_impossible_names(client: TestClient) -> None:
    assert client.get("/projects/Bad%20Name").status_code == 422
    response = client.post("/projects/Bad%20Name/checkpoints/project/approve", json={"by": HUMAN})
    assert response.status_code == 422


def test_new_only_starts_after_the_existing_events(
    backend: ApiBackend, client: TestClient, tmp_path: Path
) -> None:
    _new(client)
    lines = backend.open("demo").last_event_number()
    assert client.get("/projects/demo/events?follow=false&new_only=true").text == ""
    client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
    resumed = client.get(
        "/projects/demo/events?follow=false&new_only=true",
        headers={"Last-Event-ID": str(lines)},  # a reconnect still gets what it missed
    )
    assert _parse_sse(resumed.text)[0]["id"] == lines + 1


def test_approving_an_uncited_report_gives_the_count(
    backend: ApiBackend, client: TestClient, tmp_path: Path
) -> None:
    """H8-11 (B5): the API refuses to sign off a report citing no included paper, with the count."""
    from tests.stages.test_synthesis import HUMAN, to_synthesis

    flow = backend.create("uncited", "Uncited", "scoping")
    to_synthesis(flow)
    flow.start_drafting("synthesis", by=HUMAN)
    flow.store.write_version("report", "# Report\n\n## References\n\n")
    flow.submit("synthesis", summary="by hand", by=HUMAN)
    refused = client.post("/projects/uncited/checkpoints/synthesis/approve", json={"by": HUMAN})
    assert refused.status_code == 409
    assert "report v1 cites none of the 2 papers included" in refused.json()["detail"]


# ---- every checkpoint's view (H5-1a) -------------------------------------------------------------


def test_every_checkpoint_view_matches_the_cli(
    backend: ApiBackend,
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.core.stages import CHECKPOINTS
    from literate.runtime.cost import CostTracker
    from literate.runtime.fake import FakeRuntime, FakeTurn
    from literate.stages.synthesis import run_synthesis
    from tests.core.test_synthesis import _output
    from tests.stages.test_synthesis import to_synthesis

    flow = backend.create("views", "Views", "scoping")
    to_synthesis(flow)  # people screened and answered; the review is approved
    tracker = CostTracker(flow.store, budget_usd=5.0)
    assert run_synthesis(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker).ok
    shown = [c for c in flow.machine.checkpoints if c != "done"]
    assert len(shown) == 8  # a scoping review: no full-text screening or appraisal
    assert set(CHECKPOINTS) - set(shown) == {"done", "filter.fulltext", "appraisal"}
    for checkpoint in shown:
        api = client.get(f"/projects/views/checkpoints/{checkpoint}")
        assert api.status_code == 200, checkpoint
        assert api.json() == _cli_json(backend, capsys, "show", "views", checkpoint), checkpoint
    report = client.get("/projects/views/checkpoints/synthesis").json()
    assert report["document"] == "report" and report["version"] == 1
    review = client.get("/projects/views/checkpoints/review").json()
    assert review["calibration"] is None and len(review["answers"]) == 6
    assert client.get("/projects/views/checkpoints/done").status_code == 422


def test_views_with_data_at_every_stage_match_the_cli(
    backend: ApiBackend,
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Search runs, a merged snowball, agent decisions and agent answers: not empty views."""
    from literate.core.stages import CHECKPOINTS
    from literate.runtime.cost import CostTracker
    from literate.runtime.fake import FakeRuntime, FakeTurn
    from literate.stages.filter import run_filter
    from literate.stages.review import run_review
    from literate.stages.search import run_searches
    from literate.stages.snowball import run_snowball
    from tests.stages import test_filter, test_review
    from tests.stages.test_search import HUMAN, SEEDS, Provider, _planned, _to_gather_search
    from tests.stages.test_snowball import GO, _selection, provider

    # A: plan, approved queries and full runs; a merged snowball; agent filter decisions
    flow = backend.create("rich", "Rich", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    runtime = FakeRuntime([FakeTurn.final(_selection(GO))], tracker)
    assert run_snowball(flow, runtime, tracker, provider=provider, limit=3).ok
    flow.approve("gather.snowball", by=HUMAN)
    test_filter.label_sample(flow)
    checklist = {
        "checks": [{"id": "I1", "verdict": "met", "reason": "Evaluates an LLM."}],
        "reason": "Fits.",
        "confidence": 0.9,
    }
    screening = FakeRuntime(lambda messages: FakeTurn.final(checklist), tracker)
    assert run_filter(flow, screening, tracker).ok
    # B: agent answers at review
    other = backend.create("answered", "Answered", "scoping")
    test_review._to_review(other, start=False, blank=False)
    answering = FakeRuntime(lambda messages: FakeTurn.final(test_review._output()), tracker)
    assert run_review(other, answering, CostTracker(other.store, budget_usd=5.0)).ok

    for slug in ("rich", "answered"):
        for checkpoint in (c for c in CHECKPOINTS if c != "done"):
            api = client.get(f"/projects/{slug}/checkpoints/{checkpoint}").json()
            assert api == _cli_json(backend, capsys, "show", slug, checkpoint), (slug, checkpoint)
    search = client.get("/projects/rich/checkpoints/gather.search").json()
    assert len(search["runs"]) == 2 and search["identification"]["records_from_databases"] == 6
    snowball = client.get("/projects/rich/checkpoints/gather.snowball").json()
    assert snowball["records_from_citation_searching"] == 1
    screened = client.get("/projects/rich/checkpoints/filter").json()
    assert screened["decisions"] and screened["decisions"][0]["checks"]
    answers = client.get("/projects/answered/checkpoints/review").json()
    assert {a["source"] for a in answers["answers"]} == {"agent"}
    assert answers["calibration"]["sample"]


def test_a_followed_stream_sends_what_is_recorded_after_it_starts(
    backend: ApiBackend, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GET …/events`` (following, the default) through the server itself: an event recorded
    after the stream starts is sent, and the stream ends when the client goes away."""
    monkeypatch.setattr("literate.api.projects.POLL_SECONDS", 0.01)
    _new(client)
    store = backend.open("demo")
    first = store.last_event_number()

    def record_late() -> None:
        store.append("events", Event(kind="late"))
        from django.db import connections

        connections.close_all()  # this thread's connection, closed as a request's would be

    async def follow() -> tuple[int, bytes]:
        disconnect, late, started = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sent = {"request": False}
        status: list[int] = []
        body = bytearray()

        async def receive() -> dict[str, Any]:
            if not sent["request"]:
                sent["request"] = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status.append(message["status"])
                started.set()
            elif message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
                if b"event: late" in body:
                    late.set()

        path = "/api/projects/demo/events"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},  # 2.0: the app listens for the disconnect
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"new_only=true",
            "root_path": "",
            "headers": [  # the client's session (H12-1)
                (b"host", b"testserver"),
                (b"cookie", "; ".join(f"{k}={v}" for k, v in client.cookies.items()).encode()),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        served = asyncio.ensure_future(client.app(scope, receive, send))
        await asyncio.wait_for(
            started.wait(), 10
        )  # the stream has started (after new_only's start)
        await asyncio.sleep(0.05)  # and sent nothing: no event is new
        assert not body.strip()
        await asyncio.to_thread(record_late)
        await asyncio.wait_for(late.wait(), 10)
        disconnect.set()  # the browser closes the tab
        await asyncio.wait_for(served, 10)
        return status[0], bytes(body)

    status, body = asyncio.run(follow())
    assert status == 200
    assert body.decode().startswith(f"id: {first + 1}\nevent: late\n")


def test_progress_of_a_checkpoint(backend: ApiBackend, client: TestClient) -> None:
    _new(client)
    store = backend.open("demo")
    key = store.write_pages("a", [PageText(page=1, text="Text of a.")])
    store.write_paper(PaperRecord(id="a", title="Paper a", text_path=key))
    store.write_paper(PaperRecord(id="b", title="Paper b"))
    read = client.get("/projects/demo/progress/gather.upload")
    assert read.status_code == 200
    assert read.json() == {
        "progress": {
            "checkpoint": "gather.upload",
            "unit": "papers",
            "done": 1,
            "total": 2,
            "what": "read",
        }
    }
    assert client.get("/projects/demo/progress/filter").json()["progress"]["total"] == 2
    # no per-paper work, or not a stage of a scoping review: no bar
    for checkpoint in ("scoping", "synthesis", "appraisal", "filter.fulltext"):
        assert client.get(f"/projects/demo/progress/{checkpoint}").json() == {"progress": None}
    assert client.get("/projects/demo/progress/nowhere").status_code == 422
    assert client.get("/projects/missing/progress/filter").status_code == 404
    # a read: a read-only member may ask
    backend.own("demo", "rita", "read-only")
    assert backend.client(user="rita").get("/projects/demo/progress/filter").status_code == 200


def test_the_protocols_versions_and_one_versions_text(
    backend: ApiBackend, client: TestClient
) -> None:
    _new(client)
    assert client.get("/projects/demo/protocol/versions").json() == {"in_force": 0, "versions": []}
    assert client.get("/projects/demo/protocol/versions/1").status_code == 404
    client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN})
    url = "/projects/demo/checkpoints/scoping/protocol"
    assert client.put(url, json={"by": HUMAN, "text": PROTOCOL}).status_code == 200
    client.post("/projects/demo/checkpoints/scoping/approve", json={"by": HUMAN})
    listed = client.get("/projects/demo/protocol/versions").json()
    assert listed["in_force"] == 1 and [v["version"] for v in listed["versions"]] == [1]
    (version,) = listed["versions"]
    assert version["in_force"] and version["adopted"] and version["written"]
    assert version["edited"]["by"] == TEST_USER and version["adopted_by"]["by"] == TEST_USER
    assert version["counts_now"] == {"screening": True, "answers": "all", "questions": ["Q1"]}
    assert version["records"]["screening"] == {"agent": 0, "people": 0}
    one = client.get("/projects/demo/protocol/versions/1").json()
    assert one["version"] == 1 and one["text"].startswith("review_question: Why\n")
    assert one["text"] == backend.open("demo").read_version("protocol", 1)
    assert one["protocol"]["review_question"] == "Why"
    # a version whose text cannot be read as a protocol still gives its text
    backend.open("demo").write_version("protocol", "not: [a protocol")
    broken = client.get("/projects/demo/protocol/versions/2")
    assert broken.status_code == 200 and broken.json()["protocol"] is None
    assert broken.json()["text"] == "not: [a protocol"
    assert [
        v["version"] for v in client.get("/projects/demo/protocol/versions").json()["versions"]
    ] == [1, 2]
    # unknown versions, and reads for a read-only member
    assert client.get("/projects/demo/protocol/versions/9").status_code == 404
    assert client.get("/projects/demo/protocol/versions/x").status_code == 422
    backend.own("demo", "rita", "read-only")
    reader = backend.client(user="rita")
    assert reader.get("/projects/demo/protocol/versions").status_code == 200
    assert reader.get("/projects/demo/protocol/versions/1").status_code == 200
