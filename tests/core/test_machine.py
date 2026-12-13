"""Stage machine: transitions, approval rule, persistence, resume (issue #6, H0-3)."""

from __future__ import annotations

import contextlib
import random
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from literate.core.machine import (
    AUTO_APPROVE_ENV,
    ApprovalError,
    StageMachine,
    TransitionError,
)
from literate.core.models import Event
from literate.core.stages import CHECKPOINTS
from literate.core.store import CorruptProjectError, ProjectStore

ROOT = Path(__file__).resolve().parents[2]
HUMAN = "dana"


@pytest.fixture(autouse=True)
def _no_auto_approve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo review", "scoping")


@pytest.fixture
def machine(store: ProjectStore) -> StageMachine:
    return StageMachine(store)


def _pass(machine: StageMachine, stage: str) -> None:
    """Draft, submit and approve one checkpoint."""
    machine.start_drafting(stage)
    machine.submit(stage, summary=f"{stage} draft")
    machine.approve(stage, by=HUMAN)


# ---- basics --------------------------------------------------------------------------------------


def test_new_project_starts_at_project(machine: StageMachine) -> None:
    assert machine.current_checkpoint == "project"
    assert machine.stage == "project"
    assert machine.status == "not_started"
    assert not machine.is_done
    assert machine.history() == []


def test_happy_path_through_all_checkpoints(machine: StageMachine, store: ProjectStore) -> None:
    for checkpoint in machine.checkpoints[:-1]:
        assert machine.current_checkpoint == checkpoint
        assert machine.status == "not_started"
        machine.start_drafting(checkpoint)
        assert machine.status == "drafting"
        machine.submit(checkpoint, summary="ready")
        assert machine.status == "awaiting_review"
        machine.approve(checkpoint, by=HUMAN)
    assert machine.is_done
    assert machine.current_checkpoint == "done"
    assert machine.status == "approved"
    assert machine.stage == "done"
    meta = store.meta
    assert (meta.current_stage, meta.stage_status) == ("done", "approved")
    assert machine.current_checkpoint == "done"
    assert StageMachine(store).history()[6].stage == "gather.upload"


def test_send_back_and_redraft(machine: StageMachine) -> None:
    machine.start_drafting("project")
    machine.submit("project")
    machine.send_back("project", note="rename the project", by=HUMAN)
    assert machine.status == "sent_back"
    assert machine.current_checkpoint == "project"  # a send-back never advances
    machine.start_drafting("project")
    assert machine.status == "drafting"
    assert machine.send_back_notes("project") == ["rename the project"]
    machine.submit("project")
    with pytest.raises(TransitionError, match="needs a note"):
        machine.send_back("project", note="  ", by=HUMAN)
    assert machine.status == "awaiting_review"
    assert machine.send_back_notes("project") == ["rename the project"]


def test_fail_and_retry(machine: StageMachine) -> None:
    machine.start_drafting("project")
    machine.fail("project", reason="tool error: read_brief timed out")
    assert machine.status == "failed"
    assert machine.current_checkpoint == "project"
    machine.start_drafting("project")  # retry
    machine.submit("project")
    machine.fail("project", reason="validation failed", by="system")
    assert machine.status == "failed"
    assert machine.history()[-1].data["reason"] == "validation failed"


@pytest.mark.parametrize(
    ("setup", "action"),
    [
        ([], "submit"),
        ([], "approve"),
        ([], "send_back"),
        ([], "fail"),
        (["start_drafting"], "start_drafting"),
        (["start_drafting"], "approve"),
        (["start_drafting"], "send_back"),
        (["start_drafting", "submit"], "start_drafting"),
        (["start_drafting", "submit"], "submit"),
        (["start_drafting", "submit", "send_back"], "submit"),
        (["start_drafting", "submit", "send_back"], "approve"),
        (["start_drafting", "submit", "send_back"], "send_back"),
        (["start_drafting", "submit", "send_back"], "fail"),
        (["start_drafting", "fail"], "submit"),
        (["start_drafting", "fail"], "approve"),
        (["start_drafting", "fail"], "fail"),
    ],
)
def test_invalid_transitions_change_nothing(
    machine: StageMachine, store: ProjectStore, setup: list[str], action: str
) -> None:
    for step in setup:
        _do(machine, step, "project")
    before = (machine.current_checkpoint, machine.status, len(machine.history()), store.meta)
    with pytest.raises(TransitionError):
        _do(machine, action, "project")
    after = (machine.current_checkpoint, machine.status, len(machine.history()), store.meta)
    assert after == before


def _do(machine: StageMachine, action: str, stage: str, by: str = HUMAN) -> None:
    if action == "start_drafting":
        machine.start_drafting(stage)
    elif action == "submit":
        machine.submit(stage, summary="s")
    elif action == "approve":
        machine.approve(stage, by=by)
    elif action == "send_back":
        machine.send_back(stage, note="change it", by=by)
    elif action == "fail":
        machine.fail(stage, reason="boom")
    elif action == "reopen":
        machine.reopen(stage, note="accepted; continue", by=by)
    else:  # pragma: no cover
        raise AssertionError(action)


def test_only_current_checkpoint_accepts_actions(machine: StageMachine) -> None:
    for other in CHECKPOINTS[1:]:
        with pytest.raises(TransitionError, match="current checkpoint is 'project'"):
            machine.start_drafting(other)
    with pytest.raises(TransitionError):
        machine.start_drafting("gather")  # a stage name, not a checkpoint
    assert machine.status == "not_started"
    machine.start_drafting("project")
    machine.submit("project")
    with pytest.raises(TransitionError):
        machine.approve("scoping", by=HUMAN)
    assert machine.current_checkpoint == "project"


# ---- the approval rule ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "by", ["", "agent", "system", "auto", " agent ", "kim ", "kim\n## Stage log", "a\tb"]
)
def test_approve_requires_human(machine: StageMachine, store: ProjectStore, by: str) -> None:
    machine.start_drafting("project")
    machine.submit("project")
    events_before = len(machine.history())
    with pytest.raises(ApprovalError):
        machine.approve("project", by=by)
    assert machine.current_checkpoint == "project"
    assert machine.status == "awaiting_review"
    assert len(machine.history()) == events_before
    assert store.meta.current_stage == "project"
    machine.approve("project", by="reviewer-1")  # any other non-empty id is a human
    assert machine.current_checkpoint == "scoping"


@pytest.mark.parametrize("by", ["", "agent", "system", "auto"])
def test_send_back_requires_human(
    machine: StageMachine, store: ProjectStore, by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")  # even then, 'auto' cannot write a send-back note
    machine.start_drafting("project")
    machine.submit("project")
    with pytest.raises(ApprovalError):
        machine.send_back("project", note="change it", by=by)
    assert machine.status == "awaiting_review"
    assert len(machine.history()) == 2
    machine.send_back("project", note="change it", by=HUMAN)
    assert machine.status == "sent_back"


def test_auto_approve_only_with_env(
    machine: StageMachine, store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.start_drafting("project")
    machine.submit("project")
    for value in ["", "0", "true", "yes"]:
        monkeypatch.setenv(AUTO_APPROVE_ENV, value)
        with pytest.raises(ApprovalError, match=AUTO_APPROVE_ENV):
            machine.approve("project", by="auto")
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    machine.approve("project", by="auto")
    assert machine.current_checkpoint == "scoping"
    approval = machine.history()[-1]
    assert approval.kind == "stage.approve"
    assert approval.by == "auto"
    assert approval.stage == "project"
    # the flag does not let an agent approve
    machine.start_drafting("scoping")
    machine.submit("scoping")
    with pytest.raises(ApprovalError):
        machine.approve("scoping", by="agent")


# ---- property-style ------------------------------------------------------------------------------

NON_APPROVE_ACTIONS = ["start_drafting", "submit", "send_back", "fail", "reopen"]
ACTORS = ["", "agent", "system", "auto", HUMAN, "reviewer-2"]


def _random_machine_runs(
    seed: int, actions: list[str], tmp_path: Path, observe: Callable[[StageMachine], None]
) -> None:
    rng = random.Random(seed)
    for run in range(40):
        store = ProjectStore.create(tmp_path, f"run-{seed}-{run}", "p", "scoping")
        machine = StageMachine(store)
        for _ in range(60):
            action = rng.choice(actions)
            stage = machine.current_checkpoint if rng.random() < 0.8 else rng.choice(CHECKPOINTS)
            by = rng.choice(ACTORS)
            with contextlib.suppress(TransitionError):
                _do(machine, action, stage, by=by)
            observe(machine)


def test_property_nothing_advances_without_approve(tmp_path: Path) -> None:
    def observe(machine: StageMachine) -> None:
        assert machine.current_checkpoint == "project"
        assert not machine.is_done

    for seed in range(5):
        _random_machine_runs(seed, NON_APPROVE_ACTIONS, tmp_path, observe)


def test_property_advances_equal_approvals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Across random sequences (auto-approve on for some), every advance is one approve event."""
    positions: list[int] = []

    def observe(machine: StageMachine) -> None:
        events = machine.history()
        approvals = [e for e in events if e.kind == "stage.approve"]
        assert all(e.by not in {"", "agent", "system"} for e in approvals)
        decisions = [
            e for e in events if e.kind in {"stage.approve", "stage.send_back", "stage.reopen"}
        ]
        assert all(e.by not in {"", "agent", "system"} for e in decisions)
        index = CHECKPOINTS.index(machine.current_checkpoint)
        assert index == len(approvals)  # position == number of approvals, always
        positions.append(index)

    for seed in range(5):
        if seed % 2:
            monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
        else:
            monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
        _random_machine_runs(seed, [*NON_APPROVE_ACTIONS, "approve"], tmp_path, observe)
    assert max(positions) > 0  # the sequences did advance sometimes


# ---- persistence and resume ----------------------------------------------------------------------


def test_transitions_are_logged(machine: StageMachine, store: ProjectStore) -> None:
    machine.start_drafting("project")
    machine.submit("project", summary="created")
    machine.send_back("project", note="fix the name", by=HUMAN)
    machine.start_drafting("project")
    machine.submit("project", summary="renamed")
    machine.approve("project", by=HUMAN)
    kinds = [e.kind for e in store.read("events")]
    assert kinds == [
        "stage.start_drafting",
        "stage.submit",
        "stage.send_back",
        "stage.start_drafting",
        "stage.submit",
        "stage.approve",
    ]
    approve = store.read("events")[-1]
    assert approve.stage == "project"
    assert approve.by == HUMAN
    assert approve.data == {
        "from_status": "awaiting_review",
        "to_status": "approved",
        "current_stage": "scoping",
        "current_status": "not_started",
    }
    submit = store.read("events")[1]
    assert submit.data["summary"] == "created"
    assert submit.by == "agent"
    assert (store.meta.current_stage, store.meta.stage_status) == ("scoping", "not_started")


def test_failure_reason_is_the_latest_while_failed(machine: StageMachine) -> None:
    assert machine.failure_reason() is None
    machine.start_drafting("project")
    machine.fail("project", "first")
    machine.start_drafting("project")
    machine.fail("project", "second")
    assert machine.failure_reason() == "second"
    machine.start_drafting("project")  # drafting again: no longer failed
    assert machine.failure_reason() is None


def test_send_back_notes_accumulate(machine: StageMachine) -> None:
    assert machine.send_back_notes("project") == []
    for note in ["first note", "second note"]:
        machine.start_drafting("project")
        machine.submit("project")
        machine.send_back("project", note=note, by=HUMAN)
    assert machine.send_back_notes("project") == ["first note", "second note"]
    assert machine.send_back_notes("scoping") == []
    _pass(machine, "project")
    assert machine.send_back_notes("project") == ["first note", "second note"]


def test_resume_after_reopen(store: ProjectStore, tmp_path: Path) -> None:
    machine = StageMachine(store)
    _pass(machine, "project")
    _pass(machine, "scoping")
    machine.start_drafting("gather.upload")
    machine.submit("gather.upload")
    machine.send_back("gather.upload", note="add the two missing PDFs", by=HUMAN)

    resumed = StageMachine(ProjectStore.open(tmp_path, "demo"))
    assert resumed.current_checkpoint == "gather.upload"
    assert resumed.stage == "gather"
    assert resumed.status == "sent_back"
    assert resumed.send_back_notes("gather.upload") == ["add the two missing PDFs"]
    resumed.start_drafting("gather.upload")  # continues from where it was, not from step 0
    assert len(resumed.history()) == 10


def test_event_is_written_before_meta(
    store: ProjectStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the project.yaml write fails, the event is already on disk and the instance follows it."""
    machine = StageMachine(store)
    machine.start_drafting("project")

    def boom(self: ProjectStore, **changes: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(ProjectStore, "update_meta", boom)
        with pytest.raises(OSError, match="disk full"):
            machine.submit("project", summary="s")
    assert machine.status == "awaiting_review"  # the instance matches the log
    assert [e.kind for e in store.read("events")] == ["stage.start_drafting", "stage.submit"]
    assert store.meta.stage_status == "drafting"  # the cache is stale ...
    resumed = StageMachine(ProjectStore.open(tmp_path, "demo"))
    assert resumed.status == "awaiting_review"  # ... and repaired on the next start
    assert ProjectStore.open(tmp_path, "demo").meta.stage_status == "awaiting_review"
    machine.approve("project", by=HUMAN)  # no duplicate submit event is needed or produced
    assert [e.kind for e in store.read("events")][-1] == "stage.approve"
    assert len(store.read("events")) == 3


def test_resume_repairs_meta_from_events(store: ProjectStore, tmp_path: Path) -> None:
    machine = StageMachine(store)
    _pass(machine, "project")
    machine.start_drafting("scoping")
    # simulate a crash after the event was appended but before project.yaml was updated
    store.update_meta(current_stage="project", stage_status="awaiting_review")
    resumed = StageMachine(ProjectStore.open(tmp_path, "demo"))
    assert (resumed.current_checkpoint, resumed.status) == ("scoping", "drafting")
    meta = ProjectStore.open(tmp_path, "demo").meta
    assert (meta.current_stage, meta.stage_status) == ("scoping", "drafting")
    # a project with no stage events at all trusts project.yaml
    fresh = ProjectStore.create(tmp_path, "fresh", "Fresh", "scoping")
    assert StageMachine(fresh).current_checkpoint == "project"
    fresh.update_meta(current_stage="nowhere")
    with pytest.raises(CorruptProjectError, match="unknown checkpoint"):
        StageMachine(ProjectStore.open(tmp_path, "fresh"))


def test_corrupt_last_event_is_rejected_without_touching_meta(
    store: ProjectStore, tmp_path: Path
) -> None:
    machine = StageMachine(store)
    machine.start_drafting("project")
    before = (store.path / "project.yaml").read_bytes()
    bad = Event(
        kind="stage.submit",
        stage="project",
        data={"current_stage": "nowhere", "current_status": "drafting"},
    )
    store.append("events", bad)
    with pytest.raises(CorruptProjectError, match="last stage event names unknown checkpoint"):
        StageMachine(ProjectStore.open(tmp_path, "demo"))
    assert (store.path / "project.yaml").read_bytes() == before
    store.append(
        "events",
        Event(
            kind="stage.x",
            stage="project",
            data={"current_stage": "project", "current_status": "sideways"},
        ),
    )
    with pytest.raises(CorruptProjectError, match="unknown status 'sideways'"):
        StageMachine(ProjectStore.open(tmp_path, "demo"))
    assert (store.path / "project.yaml").read_bytes() == before


def test_done_is_terminal(machine: StageMachine) -> None:
    for checkpoint in machine.checkpoints[:-1]:
        _pass(machine, checkpoint)
    assert machine.is_done
    for action in [*NON_APPROVE_ACTIONS, "approve"]:
        with pytest.raises(TransitionError):
            _do(machine, action, "done")
    assert machine.status == "approved"
    approvals = [e for e in machine.history() if e.kind == "stage.approve"]
    assert len(approvals) == len(machine.checkpoints) - 1


# ---- design rule ---------------------------------------------------------------------------------

# Assignments and keyword arguments only (`=(?!=)` skips `==` comparisons, which the CLI and API
# legitimately make). A tripwire, not a proof: `update_meta(**{"current_stage": ...})` would pass.
STAGE_FIELD_WRITE = re.compile(r"\b(current_stage|stage_status)\s*=(?!=)")


def test_only_machine_changes_stage_fields() -> None:
    """Nothing but the machine may set current_stage / stage_status (SPEC §2 rule 1)."""
    assert STAGE_FIELD_WRITE.search('store.update_meta(current_stage="x")')
    assert STAGE_FIELD_WRITE.search("meta.stage_status = 'x'")
    assert not STAGE_FIELD_WRITE.search('if meta.current_stage == "done":')
    src = ROOT / "src"
    offenders = [
        str(f.relative_to(src))
        for f in src.rglob("*.py")
        if f.relative_to(src) != Path("literate/core/machine.py")
        and STAGE_FIELD_WRITE.search(f.read_text())
    ]
    assert offenders == [], offenders


# ---- reopen (H2-4c) ------------------------------------------------------------------------------


def test_reopen_returns_a_reviewed_draft_to_drafting(
    machine: StageMachine, store: ProjectStore
) -> None:
    machine.start_drafting("project")
    machine.submit("project", summary="s")
    machine.reopen("project", note="part one accepted", by=HUMAN, data={"plan_version": 2})
    assert machine.current_checkpoint == "project" and machine.status == "drafting"
    event = store.read("events")[-1]
    assert event.kind == "stage.reopen" and event.by == HUMAN
    assert event.data["note"] == "part one accepted" and event.data["plan_version"] == 2
    assert machine.send_back_notes("project") == []  # not the agent's context
    assert StageMachine(store).status == "drafting"  # replayed after a restart


@pytest.mark.parametrize("by", ["", "agent", "system", " dana", "auto"])
def test_reopen_needs_a_human(machine: StageMachine, by: str) -> None:
    machine.start_drafting("project")
    machine.submit("project")
    with pytest.raises(ApprovalError):
        machine.reopen("project", note="x", by=by)
    assert machine.status == "awaiting_review"


def test_reopen_by_auto_only_with_the_flag(
    machine: StageMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    machine.start_drafting("project")
    machine.submit("project")
    machine.reopen("project", note="eval", by="auto")
    assert machine.status == "drafting"


def test_reopen_needs_a_note_and_awaiting_review(machine: StageMachine) -> None:
    with pytest.raises(TransitionError, match="not_started"):
        machine.reopen("project", note="x", by=HUMAN)
    machine.start_drafting("project")
    machine.submit("project")
    with pytest.raises(TransitionError, match="note"):
        machine.reopen("project", note="  ", by=HUMAN)
    assert machine.status == "awaiting_review"


# ---- going back (H2-15a) -------------------------------------------------------------------------


def test_go_back_to_an_earlier_checkpoint(machine: StageMachine, store: ProjectStore) -> None:
    for checkpoint in ("project", "scoping", "gather.upload"):
        _pass(machine, checkpoint)
    machine.start_drafting("gather.search")
    machine.go_back("gather.upload", "add two more papers", by=HUMAN)
    assert (machine.current_checkpoint, machine.status) == ("gather.upload", "awaiting_review")
    event = machine.history()[-1]
    assert event.kind == "stage.go_back" and event.stage == "gather.upload" and event.by == HUMAN
    assert event.data["note"] == "add two more papers"
    assert (event.data["from_stage"], event.data["from_status"]) == ("gather.search", "drafting")
    assert (store.meta.current_stage, store.meta.stage_status) == (
        "gather.upload",
        "awaiting_review",
    )
    replayed = StageMachine(store)  # a restart lands at the same place
    assert (replayed.current_checkpoint, replayed.status) == ("gather.upload", "awaiting_review")
    # approved again, the review moves forward as usual and gather.search is done again
    machine.approve("gather.upload", by=HUMAN)
    assert (machine.current_checkpoint, machine.status) == ("gather.search", "not_started")
    assert machine.send_back_notes("gather.upload") == []  # the note is the record, not agent input


def test_go_back_from_the_end(machine: StageMachine) -> None:
    for checkpoint in machine.checkpoints[:-1]:
        _pass(machine, checkpoint)
    assert machine.is_done
    machine.go_back("scoping", "the question changed", by=HUMAN)
    assert (machine.current_checkpoint, machine.status) == ("scoping", "awaiting_review")
    assert not machine.is_done


@pytest.mark.parametrize(
    ("to", "by", "error", "match"),
    [
        ("project", "agent", ApprovalError, "human id"),
        ("project", "auto", ApprovalError, "'auto'"),
        ("scoping", HUMAN, TransitionError, "not before the current checkpoint"),
        ("filter", HUMAN, TransitionError, "not before the current checkpoint"),
        ("nowhere", HUMAN, TransitionError, "not a checkpoint"),
        ("done", HUMAN, TransitionError, "not a checkpoint"),
    ],
)
def test_go_back_refusals_write_nothing(
    machine: StageMachine,
    store: ProjectStore,
    monkeypatch: pytest.MonkeyPatch,
    to: str,
    by: str,
    error: type[Exception],
    match: str,
) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")  # even in the eval, auto never goes back
    _pass(machine, "project")
    events = store.read("events")
    with pytest.raises(error, match=match):
        machine.go_back(to, "why", by=by)
    assert store.read("events") == events
    assert (machine.current_checkpoint, machine.status) == ("scoping", "not_started")
