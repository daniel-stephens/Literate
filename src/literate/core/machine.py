"""The stage machine: the only code that moves a project between checkpoints (SPEC §3.2).

Design rule 1 (agents propose, people decide) is enforced here, not in a prompt: the only
transition that advances to the next checkpoint is :meth:`StageMachine.approve`, and it demands a
human approver. ``auto`` is accepted only when ``LITERATE_AUTO_APPROVE=1`` (the eval) and is
recorded as ``by: "auto"``.

Persistence: every transition appends a ``stage.<action>`` :class:`~literate.core.models.Event` to
``events.jsonl`` *first*, then updates ``project.yaml``. The events log is the source of truth; on
construction the machine replays it and repairs ``project.yaml`` if a crash left it behind. So a
restarted process resumes at exactly the checkpoint and status it was at.

Nothing else may change ``current_stage`` or ``stage_status``; a test scans ``src/`` for that.
"""

from __future__ import annotations

import os
from typing import Any

from literate.core.models import Event
from literate.core.stages import CHECKPOINTS, Status, next_checkpoint, stage_of
from literate.core.store import ProjectStore

AUTO_APPROVE_ENV = "LITERATE_AUTO_APPROVE"
AUTO_APPROVER = "auto"
# Ids that can never approve: agents and the system itself. Anything else non-empty is a human id.
RESERVED_APPROVERS = frozenset({"", AUTO_APPROVER, "agent", "system"})

EVENT_PREFIX = "stage."


class TransitionError(Exception):
    """The requested transition is not allowed from the current checkpoint and status."""


class ApprovalError(TransitionError):
    """The approver may not approve: an agent, an empty id, or ``auto`` without the env flag."""


def auto_approve_enabled() -> bool:
    """Whether ``LITERATE_AUTO_APPROVE=1`` is set (the eval's unattended mode)."""
    return os.environ.get(AUTO_APPROVE_ENV, "") == "1"


class StageMachine:
    """Checkpoint transitions for one project, persisted through its :class:`ProjectStore`.

    Transitions (``stage`` must be the current checkpoint):

    ========================  ====================================  ==================
    method                    allowed from                          result
    ========================  ====================================  ==================
    ``start_drafting``        not_started, sent_back, failed        drafting
    ``submit``                drafting                              awaiting_review
    ``approve``               awaiting_review                       approved, then the next
                                                                    checkpoint at not_started
    ``send_back``             awaiting_review                       sent_back
    ``fail``                  drafting, awaiting_review             failed
    ========================  ====================================  ==================
    """

    def __init__(self, store: ProjectStore) -> None:
        self._store = store
        meta = store.meta
        replayed = self._replay()
        if replayed is None:
            stage, status = meta.current_stage, meta.stage_status
        else:
            stage, status = replayed
            if (stage, status) != (meta.current_stage, meta.stage_status):
                # project.yaml lags events.jsonl (crash between the two writes): repair the cache.
                store.update_meta(current_stage=stage, stage_status=status)
        if stage not in CHECKPOINTS:
            raise TransitionError(f"project.yaml names unknown checkpoint {stage!r}")
        self._stage = stage
        self._status: str = status

    # ---- state -----------------------------------------------------------------------------------

    @property
    def current_checkpoint(self) -> str:
        """The checkpoint being worked on, for example ``gather.search``."""
        return self._stage

    @property
    def stage(self) -> str:
        """The stage of the current checkpoint, for example ``gather``."""
        return stage_of(self._stage)

    @property
    def status(self) -> str:
        """The current checkpoint's status (see :data:`literate.core.stages.STATUSES`)."""
        return self._status

    @property
    def is_done(self) -> bool:
        """Whether the review has passed its last checkpoint."""
        return self._stage == "done"

    def history(self) -> list[Event]:
        """All ``stage.*`` events, oldest first."""
        return [e for e in self._store.read("events") if e.kind.startswith(EVENT_PREFIX)]

    def send_back_notes(self, stage: str) -> list[str]:
        """Notes from every ``send_back`` of ``stage``, oldest first: the agent's extra context."""
        return [
            str(e.data["note"])
            for e in self.history()
            if e.kind == EVENT_PREFIX + "send_back" and e.stage == stage
        ]

    def _replay(self) -> tuple[str, str] | None:
        state = None
        for event in self.history():
            data = event.data
            if "current_stage" in data and "current_status" in data:
                state = (str(data["current_stage"]), str(data["current_status"]))
        return state

    # ---- transitions -----------------------------------------------------------------------------

    def start_drafting(self, stage: str, by: str = "agent") -> None:
        """Begin (or resume, after ``sent_back`` or ``failed``) drafting the current checkpoint."""
        self._transition(
            "start_drafting", stage, ("not_started", "sent_back", "failed"), "drafting", by
        )

    def submit(self, stage: str, summary: str = "", by: str = "agent") -> None:
        """Hand the draft to the human reviewer: ``drafting → awaiting_review``."""
        self._transition(
            "submit", stage, ("drafting",), "awaiting_review", by, {"summary": summary}
        )

    def approve(self, stage: str, by: str) -> None:
        """Approve the current checkpoint and make the next one current. Humans only.

        Args:
            stage: The current checkpoint.
            by: A human id. ``"auto"`` is accepted only when ``LITERATE_AUTO_APPROVE=1``.

        Raises:
            ApprovalError: ``by`` is empty, an agent, or ``auto`` without the env flag.
            TransitionError: ``stage`` is not current or is not awaiting review.
        """
        if not isinstance(by, str) or (by in RESERVED_APPROVERS and by != AUTO_APPROVER):
            raise ApprovalError(f"approval needs a human id, got {by!r}")
        if by == AUTO_APPROVER and not auto_approve_enabled():
            raise ApprovalError(f"'auto' may approve only when {AUTO_APPROVE_ENV}=1")
        self._transition("approve", stage, ("awaiting_review",), "approved", by, advance=True)

    def send_back(self, stage: str, note: str, by: str) -> None:
        """Return the draft to the agent with a note: ``awaiting_review → sent_back``."""
        if not note.strip():
            raise TransitionError("send_back needs a note saying what to change")
        self._transition("send_back", stage, ("awaiting_review",), "sent_back", by, {"note": note})

    def fail(self, stage: str, reason: str, by: str = "agent") -> None:
        """Record that drafting or review could not complete: ``→ failed``. Never a fake success."""
        self._transition(
            "fail", stage, ("drafting", "awaiting_review"), "failed", by, {"reason": reason}
        )

    def _transition(
        self,
        action: str,
        stage: str,
        allowed_from: tuple[str, ...],
        to_status: Status,
        by: str,
        data: dict[str, Any] | None = None,
        *,
        advance: bool = False,
    ) -> None:
        if stage != self._stage:
            raise TransitionError(
                f"cannot {action} {stage!r}: the current checkpoint is {self._stage!r}"
            )
        if self.is_done:
            raise TransitionError("the review is done; no further transitions")
        if self._status not in allowed_from:
            raise TransitionError(
                f"cannot {action} {stage!r} from status {self._status!r} "
                f"(allowed: {', '.join(allowed_from)})"
            )
        current_stage, current_status = stage, to_status
        if advance:
            following = next_checkpoint(stage)
            assert following is not None  # ``done`` is rejected above, so there is always a next
            current_stage = following
            current_status = "approved" if following == "done" else "not_started"
        event = Event(
            kind=EVENT_PREFIX + action,
            stage=stage,
            by=by,
            data={
                **(data or {}),
                "from_status": self._status,
                "to_status": to_status,
                "current_stage": current_stage,
                "current_status": current_status,
            },
        )
        self._store.append("events", event)  # the log is the source of truth: write it first
        self._store.update_meta(current_stage=current_stage, stage_status=current_status)
        self._stage, self._status = current_stage, current_status
