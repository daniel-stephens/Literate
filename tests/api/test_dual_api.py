"""No read path shows the agent's verdict before the person's blind decision (issue #384, H8-4a).

Every route that can carry a verdict is read in a systematic project whose agent screened every
paper with a reason marked ``SECRET``: the stage view, the papers, the exports, Insights, the chat
agent's context, the event stream, the screening guide's cited papers and the full-text state.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.decisions import FILTER, FULLTEXT, FULLTEXT_AGENT
from literate.core.dual import REVEALED
from literate.core.models import Decision
from literate.runtime.base import ToolCall
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages import filter as filter_stage
from literate.stages.filter import run_filter
from tests.api.backends import ApiBackend
from tests.api.test_run import Factory, client, factory  # noqa: F401  (fixtures)
from tests.core.test_dual import FIXTURE, SECOND, agent_screens, project
from tests.stages.test_filter import HUMAN, PAPERS, _output, _to_filter
from tests.stages.test_fulltext import to_fulltext

SECRET = " SECRET"


@pytest.fixture
def hidden(tmp_path: Path) -> str:
    """A systematic project ``sys`` at ``filter``: the agent screened p1-p6, nobody else."""
    flow = project(tmp_path)
    agent_screens(flow, {p: a for p, (a, _) in FIXTURE.items()}, tag=SECRET)
    return "sys"


def _clean(body: Any) -> None:
    text = body if isinstance(body, str) else json.dumps(body)
    assert "SECRET" not in text and "agent says" not in text


def test_the_stage_view_and_the_papers_hide_the_verdicts(
    client: TestClient,  # noqa: F811
    hidden: str,
) -> None:
    view = client.get(f"/projects/{hidden}/checkpoints/filter").json()
    _clean(view)
    assert sorted(view["hidden"]) == sorted(FIXTURE)
    assert view["decisions"] == [] and view["final"]["include"] == 0
    _clean(client.get(f"/projects/{hidden}/papers").json())
    _clean(client.get(f"/projects/{hidden}/papers/p1").json())
    _clean(client.get(f"/projects/{hidden}/dual").json())


def test_the_exports_and_insights_hide_the_verdicts(
    client: TestClient,  # noqa: F811
    hidden: str,
) -> None:
    assert client.post(f"/projects/{hidden}/export").is_success
    for name in ("screening.csv", "charting.csv", "fulltext_excluded.csv", "prisma.json"):
        _clean(client.get(f"/projects/{hidden}/reports/{name}").text)
    header, *rows = client.get(f"/projects/{hidden}/reports/screening.csv").text.splitlines()
    filter_phase = "blind,agent_before_reveal,adjudication,adjudicated_by"
    full_text = (
        "fulltext_decision,fulltext_blind,fulltext_agent_before_reveal,"
        "fulltext_adjudication,fulltext_adjudicated_by"
    )
    assert header.endswith(f"{filter_phase},{full_text}")  # the full-text phase too (#415)
    assert all(",include," not in r and ",exclude," not in r for r in rows)
    insights = client.get(f"/projects/{hidden}/insights").json()
    _clean(insights)
    assert insights["flow"]["agent_screened"]["count"] == 0
    assert insights["flow"]["undecided"]["count"] == len(FIXTURE)


def test_the_chat_agent_never_reads_a_verdict(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    hidden: str,
    tmp_path: Path,
) -> None:
    store = backend.open(hidden)
    calls = [ToolCall(id="c1", name="list_papers"), ToolCall(id="c2", name="read_brief")]
    runtime = FakeRuntime(
        [FakeTurn.calls(*calls), FakeTurn.final({"reply": "Nothing to say."})],
        CostTracker(store, budget_usd=1.0),
    )
    factory.runtime = runtime
    assert client.post(f"/projects/{hidden}/chat", json={"text": "what did the agent say?"}).json()[
        "ok"
    ]
    (task,) = runtime.tasks
    _clean(task.model_dump(mode="json"))
    _clean(client.get(f"/projects/{hidden}/chat").json())


def test_the_guide_cites_papers_without_their_verdict(
    client: TestClient,  # noqa: F811
    hidden: str,
) -> None:
    rule = {"criterion": "I1", "text": "An LLM must be evaluated", "from_papers": ["p1", "p2"]}
    written = client.put(f"/projects/{hidden}/screening/guide", json={"by": HUMAN, "rules": [rule]})
    assert written.is_success, written.text
    _clean(written.json())
    _clean(client.get(f"/projects/{hidden}/screening/guide").json())


def test_the_event_stream_carries_no_verdict(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate.core.flow import ProjectFlow

    flow = ProjectFlow.create(tmp_path, "run", "Run", "systematic")
    _to_filter(flow, start=False, papers=PAPERS)
    monkeypatch.setattr(filter_stage, "calibration_sample", lambda store: ["p-abs"])
    flow.decide([("p-abs", "include", "I1", "my own label")], by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    out = {**_output(e1="met"), "reason": "agent says exclude SECRET"}
    runtime = FakeRuntime([FakeTurn.final(_output()), FakeTurn.final(out)], tracker)
    outcome = run_filter(flow, runtime, tracker)
    assert outcome.ok, outcome
    stream = client.get("/projects/run/events", params={"follow": False}).text
    _clean(stream)
    assert "1 exclude" not in stream and "verdicts stay hidden" in stream
    _clean(client.get("/projects/run/checkpoints/filter").json())


def test_the_fulltext_state_and_export_hide_the_verdicts(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    flow = to_fulltext(tmp_path)
    flow.store.append(
        "decisions",
        Decision(
            paper_id="inc",
            stage=FULLTEXT,
            decision="exclude",
            criterion="E1",
            reason="agent says exclude SECRET",
            confidence=0.8,
            by=FULLTEXT_AGENT,
            protocol_version=flow.store.meta.protocol_version,
        ),
    )
    state = client.get("/projects/sys/fulltext").json()
    _clean(state)
    assert {r["paper"]: (r["agent"], r["final"]) for r in state["reports"]}["inc"] == (None, None)
    assert {r["paper"]: r["hidden"] for r in state["reports"]}["inc"] is True
    assert client.post("/projects/sys/export").is_success
    _clean(client.get("/projects/sys/reports/fulltext_excluded.csv").text)
    decided = client.post(
        "/projects/sys/fulltext/decisions",
        json={"by": HUMAN, "paper": "inc", "decision": "include", "reason": "fits"},
    )
    assert decided.json()["recorded"]["blind"] is True
    state = client.get("/projects/sys/fulltext").json()
    assert {r["paper"]: r["agent"] for r in state["reports"]}["inc"]["decision"] == "exclude"
    assert {r["paper"]: r["hidden"] for r in state["reports"]}["inc"] is False
    (phase,) = [
        p for p in client.get("/projects/sys/dual").json()["phases"] if p["stage"] == FULLTEXT
    ]
    assert [d["paper_id"] for d in phase["disagreements"]] == ["inc"]


def _agent_fulltext(flow: Any, verdicts: dict[str, tuple[str, str]]) -> None:
    for paper, (value, criterion) in verdicts.items():
        flow.store.append(
            "decisions",
            Decision(
                paper_id=paper,
                stage=FULLTEXT,
                decision=value,
                criterion=criterion,
                reason=f"agent says {value}{SECRET}",
                confidence=0.8,
                by=FULLTEXT_AGENT,
                protocol_version=flow.store.meta.protocol_version,
            ),
        )


def test_the_fulltext_counts_hide_the_verdicts(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    flow = to_fulltext(tmp_path)
    _agent_fulltext(flow, {"inc": ("include", "I1"), "uns": ("exclude", "E2")})
    counts = client.get("/projects/sys/fulltext").json()["counts"]
    assert counts["included_reports"] == 0 and counts["included_studies"] == 0
    assert counts["excluded"] == {} and counts["assessed"] == 0
    assert counts["sought"] == 3 and counts["undecided"] == 3
    decided = client.post(
        "/projects/sys/fulltext/decisions",
        json={"by": HUMAN, "paper": "inc", "decision": "include", "reason": "fits"},
    )
    assert decided.status_code == 200, decided.text
    counts = client.get("/projects/sys/fulltext").json()["counts"]
    assert counts["included_reports"] == 1 and counts["excluded"] == {}
    assert counts["undecided"] == 2  # uns's verdict is still hidden


def test_deciding_reveals_and_adjudicating_settles(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    hidden: str,
    tmp_path: Path,
) -> None:
    sent = client.post(
        f"/projects/{hidden}/decisions",
        json={"by": HUMAN, "rows": [{"paper": "p2", "decision": "exclude", "reason": "no"}]},
    )
    assert sent.json()["recorded"][0]["blind"] is True
    view = client.get(f"/projects/{hidden}/checkpoints/filter").json()
    assert [d["paper_id"] for d in view["decisions"]] == ["p2"] and "p2" not in view["hidden"]
    events = backend.open(hidden).read("events")
    assert [(e.stage, e.data) for e in events if e.kind == REVEALED] == [
        (FILTER, {"paper_id": "p2", "protocol_version": 1})
    ]
    confirmed = client.post(f"/projects/{hidden}/confirmations", json={"by": HUMAN})
    assert confirmed.status_code == 422 and "screens blind" in confirmed.json()["detail"]
    dual = client.get(f"/projects/{hidden}/dual").json()
    assert dual["dual"] is True
    (phase,) = [p for p in dual["phases"] if p["stage"] == FILTER]
    assert phase["unsettled"] == 1 and phase["disagreements"][0]["settled"] is False
    shown = phase["disagreements"][0]  # both sides' reasons, for the Disagreements panel (H8-4b)
    assert (shown["person_reason"], shown["person_criterion"]) == ("no", "manual")
    assert "SECRET" in shown["agent_reason"] and shown["adjudication_reason"] is None
    second = client.as_user(SECOND, hidden)  # a second person adjudicates, logged in (H12-3)
    settled = second.post(
        f"/projects/{hidden}/dual/adjudications",
        json={"by": SECOND, "paper": "p2", "decision": "include", "reason": "fits"},
    )
    assert settled.status_code == 200, settled.text
    assert settled.json()["adjudication"]["role"] == "adjudicate"
    none = second.post(
        f"/projects/{hidden}/dual/adjudications",
        json={"by": SECOND, "paper": "p1", "decision": "include", "reason": "fits"},
    )
    assert none.status_code == 422
    (phase,) = [
        p for p in client.get(f"/projects/{hidden}/dual").json()["phases"] if p["stage"] == FILTER
    ]
    assert phase["unsettled"] == 0 and phase["disagreements"][0]["adjudicated_by"] == SECOND
    assert phase["disagreements"][0]["adjudication_reason"] == "fits"
    assert client.post(f"/projects/{hidden}/export").is_success
    csv = client.get(f"/projects/{hidden}/reports/screening.csv").text.splitlines()
    (p2,) = [r for r in csv if r.startswith("p2,")]
    # blind; agent; adjudication; who; then five empty full-text cells: not screened there yet
    assert p2.endswith(f",yes,include,include,{SECOND},,,,,")
