"""A person writes the scoping protocol without the agent (issue H1-12a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.flow import PROTOCOL_EDITED, ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.protocol import ProtocolError, protocol_from_yaml

HUMAN = "dana"
MINE = """\
review_question: How is synthetic text corpus generation evaluated?
questions:
- {id: Q1, text: "Which generator is used?"}
inclusion:
- {id: I1, text: Generates a text corpus}
exclusion:
- {id: E1, text: Not peer reviewed}
"""


def _at_scoping(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


def _edits(flow: ProjectFlow) -> list[dict[str, object]]:
    return [{"by": e.by, **e.data} for e in flow.store.read("events") if e.kind == PROTOCOL_EDITED]


def test_before_any_draft_the_person_writes_version_1(tmp_path: Path) -> None:
    flow = _at_scoping(tmp_path)
    assert flow.machine.status == "not_started"
    assert flow.edit_protocol(MINE, by=HUMAN) == 1
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("scoping", "awaiting_review")
    written = protocol_from_yaml(flow.store.read_version("protocol", 1))
    assert written.inclusion[0].text == "Generates a text corpus"
    assert _edits(flow) == [{"by": HUMAN, "version": 1, "written": True}]
    transitions = [(e.kind, e.by) for e in flow.store.read("events") if e.kind.startswith("stage.")]
    assert transitions[-2:] == [("stage.start_drafting", HUMAN), ("stage.submit", HUMAN)]
    flow.approve("scoping", by=HUMAN)
    assert flow.store.meta.protocol_version == 1


@pytest.mark.parametrize("status", ["sent_back", "failed"])
def test_after_a_send_back_or_a_failure_the_person_writes_it(tmp_path: Path, status: str) -> None:
    flow = _at_scoping(tmp_path)
    flow.start_drafting("scoping", by="scoping-agent")
    if status == "failed":
        flow.fail("scoping", "model refused", by="scoping-agent")
    else:
        flow.store.write_version("protocol", MINE)
        flow.submit("scoping", by="scoping-agent")
        flow.send_back("scoping", "too narrow", by=HUMAN)
    assert flow.machine.status == status
    version = flow.edit_protocol(MINE, by=HUMAN)
    assert flow.machine.status == "awaiting_review"
    assert _edits(flow)[-1] == {"by": HUMAN, "version": version, "written": True}


def test_editing_a_draft_under_review_is_not_writing(tmp_path: Path) -> None:
    flow = _at_scoping(tmp_path)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", MINE)
    flow.submit("scoping", by="scoping-agent")
    assert flow.edit_protocol(MINE.replace("Which generator", "Which model"), by=HUMAN) == 2
    assert flow.machine.status == "awaiting_review"
    assert _edits(flow) == [{"by": HUMAN, "version": 2, "written": False}]


def test_refused_while_the_agent_drafts_or_for_bad_input(tmp_path: Path) -> None:
    flow = _at_scoping(tmp_path)
    with pytest.raises(ApprovalError):
        flow.edit_protocol(MINE, by="agent")
    with pytest.raises(ProtocolError):
        flow.edit_protocol("review_question: x\nquestions: []\n", by=HUMAN)
    assert flow.machine.status == "not_started"  # nothing started, nothing written
    assert flow.store.list_versions("protocol") == [] and _edits(flow) == []
    flow.start_drafting("scoping", by="scoping-agent")
    with pytest.raises(TransitionError, match="agent is drafting"):
        flow.edit_protocol(MINE, by=HUMAN)


def test_not_at_scoping(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    with pytest.raises(TransitionError, match="only at scoping; the project is at project"):
        flow.edit_protocol(MINE, by=HUMAN)


def test_a_failed_write_leaves_scoping_failed_not_drafting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = _at_scoping(tmp_path)

    def full_disk(*_: object, **__: object) -> int:
        raise OSError("No space left on device")

    monkeypatch.setattr(flow.store, "write_version", full_disk)
    with pytest.raises(OSError, match="No space"):
        flow.edit_protocol(MINE, by=HUMAN)
    assert flow.machine.status == "failed"
    monkeypatch.undo()
    assert flow.edit_protocol(MINE, by=HUMAN) == 1  # the person can simply try again
    assert flow.machine.status == "awaiting_review"
