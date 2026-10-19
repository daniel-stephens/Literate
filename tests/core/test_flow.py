"""The project flow: approvals update the brief (issue H1-1)."""

from __future__ import annotations

import contextlib
import random
from pathlib import Path

import pytest

from literate.core.brief import section
from literate.core.flow import BRIEF_FAILED, BRIEF_UPDATED, FLOW_ACTOR, ProjectFlow
from literate.core.machine import AUTO_APPROVE_ENV, StageMachine, TransitionError
from literate.core.stages import CHECKPOINTS
from literate.core.store import ProjectStore, StoreError

HUMAN = "dana"


@pytest.fixture(autouse=True)
def _no_auto_approve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")


def test_create(flow: ProjectFlow, tmp_path: Path) -> None:
    assert flow.machine.current_checkpoint == "project"
    assert flow.machine.status == "awaiting_review"
    latest = flow.store.read_latest("brief")
    assert latest is not None and latest[0] == 1 and "# Brief: Demo review" in latest[1]
    assert [e.kind for e in flow.store.read("events")] == ["stage.start_drafting", "stage.submit"]
    assert all(e.by == FLOW_ACTOR for e in flow.store.read("events"))
    reopened = ProjectFlow.open(tmp_path, "demo")
    assert reopened.machine.current_checkpoint == "project"
    assert reopened.store.slug == "demo"


def test_approve_updates_brief(flow: ProjectFlow) -> None:
    version = flow.approve("project", by=HUMAN, summary="settings confirmed")
    assert version == 2
    assert flow.machine.current_checkpoint == "scoping"
    latest = flow.store.read_latest("brief")
    assert latest is not None and latest[0] == 2
    log = section(latest[1], "Stage log")
    assert log is not None and "project approved by dana (protocol v0): settings confirmed" in log
    events = flow.store.read("events")
    assert [e.kind for e in events[-2:]] == ["stage.approve", BRIEF_UPDATED]
    assert events[-1].data == {"version": 2, "summary": "settings confirmed", "recreated": False}
    assert events[-1].by == HUMAN and events[-1].stage == "project"
    # default summary; versions keep counting
    flow.start_drafting("scoping")
    flow.store.write_version(
        "protocol", "review_question: Why\nquestions:\n- {id: Q1, text: How}\n"
    )
    flow.submit("scoping", summary="draft")
    assert flow.approve("scoping", by=HUMAN) == 3
    latest = flow.store.read_latest("brief")
    assert (
        latest is not None
        and "scoping approved by dana (protocol v1): scoping approved" in latest[1]
    )


def test_missing_brief_is_recreated_and_recorded(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "bare", "Bare", "scoping")  # no brief written
    flow = ProjectFlow(store)
    flow.start_drafting("project", by=FLOW_ACTOR)
    flow.submit("project", by=FLOW_ACTOR)
    assert flow.approve("project", by=HUMAN) == 1
    latest = store.read_latest("brief")
    assert latest is not None and "project approved by dana" in latest[1]
    event = store.read("events")[-1]
    assert event.kind == BRIEF_UPDATED and event.data["recreated"] is True


def test_refused_approval_leaves_brief(flow: ProjectFlow) -> None:
    before = flow.store.list_versions("brief")
    for checkpoint, by in (("scoping", HUMAN), ("project", "agent"), ("project", "")):
        with pytest.raises(TransitionError):
            flow.approve(checkpoint, by=by)
    assert flow.store.list_versions("brief") == before == [1]
    assert flow.machine.current_checkpoint == "project"
    assert not [e for e in flow.store.read("events") if e.kind.startswith("brief.")]


def test_brief_failure_is_recorded(flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(kind: str, text: str) -> int:
        raise StoreError("disk full")

    monkeypatch.setattr(flow.store, "write_version", broken)
    assert flow.approve("project", by=HUMAN) is None
    assert flow.machine.current_checkpoint == "scoping"  # the approval stands
    assert flow.store.list_versions("brief") == [1]
    events = flow.store.read("events")
    assert events[-1].kind == BRIEF_FAILED and events[-1].stage == "project"
    assert events[-1].data == {"error": "StoreError: disk full"}
    assert StageMachine(flow.store).current_checkpoint == "scoping"  # persisted


def test_delegation(flow: ProjectFlow) -> None:
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.submit("scoping", summary="questions drafted", by="scoping-agent")
    flow.send_back("scoping", "add a cost question", by=HUMAN)
    assert flow.machine.status == "sent_back"
    assert flow.machine.send_back_notes("scoping") == ["add a cost question"]
    flow.start_drafting("scoping")
    flow.fail("scoping", "runtime error")
    assert flow.machine.status == "failed"
    kinds = [e.kind for e in flow.store.read("events") if e.kind.startswith("stage.")]
    assert kinds[-5:] == [
        "stage.start_drafting",
        "stage.submit",
        "stage.send_back",
        "stage.start_drafting",
        "stage.fail",
    ]
    for by in ("agent", "system", ""):
        with pytest.raises(TransitionError):
            flow.send_back("scoping", "x", by=by)
    # only the one brief version from create, none from the non-approve transitions
    assert flow.store.list_versions("brief") == [1, 2]


def _do(flow: ProjectFlow, action: str, checkpoint: str, by: str) -> None:
    if action == "approve":
        flow.approve(checkpoint, by=by)
    elif action == "send_back":
        flow.send_back(checkpoint, "note", by=by)
    elif action == "submit":
        flow.submit(checkpoint, summary="s", by=by or "agent")
    elif action == "fail":
        flow.fail(checkpoint, "reason", by=by or "agent")
    else:
        flow.start_drafting(checkpoint, by=by or "agent")


def test_no_sequence_advances_without_approve(tmp_path: Path) -> None:
    """Through the flow, as through the machine: position == number of approvals, always."""
    actions = ["start_drafting", "submit", "send_back", "fail", "approve"]
    actors = ["", "agent", "system", "auto", HUMAN, "reviewer-2"]
    advanced = False
    for seed in range(5):
        rng = random.Random(seed)
        for run in range(20):
            flow = ProjectFlow.create(tmp_path, f"run-{seed}-{run}", "p", "scoping")
            for _ in range(40):
                action = rng.choice(actions if seed % 2 else actions[:-1])
                checkpoint = (
                    flow.machine.current_checkpoint
                    if rng.random() < 0.8
                    else rng.choice(CHECKPOINTS)
                )
                with contextlib.suppress(TransitionError):
                    _do(flow, action, checkpoint, rng.choice(actors))
                events = flow.store.read("events")
                approvals = [e for e in events if e.kind == "stage.approve"]
                assert all(e.by not in {"", "agent", "system", "auto"} for e in approvals)
                index = CHECKPOINTS.index(flow.machine.current_checkpoint)
                assert index == len(approvals)
                # one brief version per approval, plus the first
                assert flow.store.list_versions("brief") == list(range(1, len(approvals) + 2))
                assert len([e for e in events if e.kind == BRIEF_UPDATED]) == len(approvals)
                advanced = advanced or index > 0
    assert advanced
