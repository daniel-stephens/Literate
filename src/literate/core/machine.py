"""The stage machine: the only code that moves a project between checkpoints (SPEC §3.2).

Design rule 1 (agents propose, people decide) is enforced here, not in a prompt: the only
transition that advances to the next checkpoint is :meth:`StageMachine.approve`, and it demands a
human approver. ``auto`` is accepted only when ``LITERATE_AUTO_APPROVE=1`` (the eval) and is
recorded as ``by: "auto"``. :meth:`StageMachine.go_back` only ever moves back, and only for a
person.

Persistence: every transition appends a ``stage.<action>`` :class:`~literate.core.models.Event` to
``events.jsonl`` *first*, then updates ``project.yaml``. The events log is the source of truth; on
construction the machine replays it and repairs ``project.yaml`` if a crash left it behind. So a
restarted process resumes at exactly the checkpoint and status it was at.

Nothing else may change ``current_stage`` or ``stage_status``; a test scans ``src/`` for that.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from literate.core.models import Event
from literate.core.review_types import UnknownBundleError, get_bundle
from literate.core.stages import (
    CHECKPOINTS,
    STATUSES,
    Status,
    is_checkpoint,
    next_checkpoint,
    stage_of,
)
from literate.core.store import CorruptProjectError
from literate.core.store_api import Store

AUTO_APPROVE_ENV = "LITERATE_AUTO_APPROVE"
AUTO_APPROVER = "auto"
# Ids that can never approve: agents and the system itself. Anything else non-empty is a human id.
RESERVED_APPROVERS = frozenset({"", AUTO_APPROVER, "agent", "system"})

EVENT_PREFIX = "stage."


class TransitionError(Exception):
    """The requested transition is not allowed from the current checkpoint and status."""


class ApprovalError(TransitionError):
    """The actor may not make a checkpoint decision (approve or send back).

    Raised for an agent, the system, an empty id, or ``auto`` without the env flag.
    """


def auto_approve_enabled() -> bool:
    """Whether ``LITERATE_AUTO_APPROVE=1`` is set (the eval's unattended mode)."""
    return os.environ.get(AUTO_APPROVE_ENV, "") == "1"


class StageMachine:
    """Checkpoint transitions for one project, persisted through its store.

    Transitions (``stage`` must be the current checkpoint):

    ========================  ====================================  ==================
    method                    allowed from                          result
    ========================  ====================================  ==================
    ``start_drafting``        not_started, sent_back, failed        drafting
    ``submit``                drafting                              awaiting_review
    ``approve``               awaiting_review                       approved, then the next
                                                                    checkpoint at not_started
    ``send_back``             awaiting_review                       sent_back
    ``reopen``                awaiting_review                       drafting
    ``fail``                  drafting, awaiting_review             failed
    ``go_back``               any (also done); ``to`` is earlier    ``to`` at awaiting_review
    ========================  ====================================  ==================
    """

    def __init__(self, store: Store) -> None:
        self._store = store
        meta = store.meta
        replayed = self._replay()
        if replayed is None:
            stage, status = meta.current_stage, meta.stage_status
            self._check_state(stage, status, "project.yaml")
        else:
            stage, status = replayed
            self._check_state(stage, status, "the last stage event")
            if (stage, status) != (meta.current_stage, meta.stage_status):
                # project.yaml lags events.jsonl (crash between the two writes): repair the cache.
                store.update_meta(current_stage=stage, stage_status=status)
        self._stage = stage
        self._status: str = status
        try:
            self._used: tuple[str, ...] = get_bundle(meta.settings_bundle).checkpoints
        except UnknownBundleError as exc:
            raise CorruptProjectError(f"project.yaml names {exc}") from exc

    @property
    def checkpoints(self) -> tuple[str, ...]:
        """The checkpoints this project's review type uses, in order (H8-0, contract C2)."""
        return self._used

    @staticmethod
    def _check_state(stage: str, status: str, source: str) -> None:
        if not is_checkpoint(stage):
            raise CorruptProjectError(f"{source} names unknown checkpoint {stage!r}")
        if status not in STATUSES:
            raise CorruptProjectError(f"{source} names unknown status {status!r}")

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

    def failure_reason(self) -> str | None:
        """Why the current checkpoint failed, while it is ``failed``; otherwise ``None``."""
        if self.status != "failed":
            return None
        stage = self.current_checkpoint
        for event in reversed(self.history()):
            if event.kind == EVENT_PREFIX + "fail" and event.stage == stage:
                return str(event.data.get("reason", "")) or None
        return None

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
        self._check_human(by, "approve", allow_auto=True)
        self._transition("approve", stage, ("awaiting_review",), "approved", by, advance=True)

    def send_back(self, stage: str, note: str, by: str) -> None:
        """Return the draft to the agent with a note: ``awaiting_review → sent_back``.

        A checkpoint decision like approve, so ``by`` must be a human id (``auto`` is not accepted:
        an unattended run has nobody to write the note).

        Raises:
            ApprovalError: ``by`` is empty, an agent, the system or ``auto``.
            TransitionError: No note, or ``stage`` is not current or not awaiting review.
        """
        self._check_human(by, "send_back", allow_auto=False)
        if not note.strip():
            raise TransitionError("send_back needs a note saying what to change")
        self._transition("send_back", stage, ("awaiting_review",), "sent_back", by, {"note": note})

    def reopen(self, stage: str, note: str, by: str, data: Mapping[str, Any] | None = None) -> None:
        """Take a draft back to drafting at a person's word: ``awaiting_review → drafting``.

        For a checkpoint whose draft is reviewed in parts (``gather.search``: the queries, then
        their results): the person accepts one part and work continues on the next. It never
        advances the checkpoint, and unlike ``send_back`` its note is not put into the agent's
        context. ``data`` (for example the plan version approved) is recorded in the same event.

        Raises:
            ApprovalError: ``by`` is not a human id (``auto`` only with the eval's env flag).
            TransitionError: no note, or ``stage`` is not current or not awaiting review.
        """
        self._check_human(by, "reopen", allow_auto=True)
        if not note.strip():
            raise TransitionError("reopen needs a note saying why")
        self._transition(
            "reopen", stage, ("awaiting_review",), "drafting", by, {**(data or {}), "note": note}
        )

    def go_back(self, to: str, note: str, by: str) -> None:
        """Return the review to the earlier checkpoint ``to`` at a person's word.

        ``to`` awaits review again with what was last approved there, so the person can change it
        (add papers, edit queries, revise the protocol) and approve it once more; the checkpoints
        after it are then done again. Nothing is removed: their earlier records stay in the
        project. It never advances, so design rule 1 holds. Allowed from any status, also once the
        review is done.

        Raises:
            ApprovalError: ``by`` is not a human id (``auto`` is never accepted).
            TransitionError: ``to`` is unknown, the current checkpoint or a later one.
        """
        self._check_human(by, "go back", allow_auto=False)
        if not is_checkpoint(to) or to == "done":
            raise TransitionError(f"cannot go back to {to!r}: not a checkpoint")
        if to not in self._used:
            raise TransitionError(f"cannot go back to {to!r}: this review type does not use it")
        if CHECKPOINTS.index(to) >= CHECKPOINTS.index(self._stage):
            raise TransitionError(
                f"cannot go back to {to!r}: it is not before the current checkpoint {self._stage!r}"
            )
        event = Event(
            kind=EVENT_PREFIX + "go_back",
            stage=to,
            by=by,
            data={
                "note": note,
                "from_stage": self._stage,
                "from_status": self._status,
                "to_status": "awaiting_review",
                "current_stage": to,
                "current_status": "awaiting_review",
            },
        )
        self._store.append("events", event)  # the log first, as in _transition
        self._stage, self._status = to, "awaiting_review"
        self._store.update_meta(current_stage=to, stage_status="awaiting_review")

    @staticmethod
    def _check_human(by: str, action: str, *, allow_auto: bool) -> None:
        require_human(by, action, allow_auto=allow_auto)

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
            following = next_checkpoint(stage, self._used)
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
        # The log is the source of truth: append the event, adopt the new state, then refresh the
        # project.yaml cache. If the cache write fails, this instance still matches the log and the
        # next StageMachine over the store repairs the file.
        self._store.append("events", event)
        self._stage, self._status = current_stage, current_status
        self._store.update_meta(current_stage=current_stage, stage_status=current_status)


def require_human(by: str, action: str, *, allow_auto: bool = False) -> None:
    """Refuse ``by`` unless it is a human id: the rule behind approve, send-back and edits.

    ``auto`` passes only with ``allow_auto`` and ``LITERATE_AUTO_APPROVE=1`` (eval approvals).

    Raises:
        ApprovalError: ``by`` is empty, reserved, padded or not printable, or ``auto`` where it is
            not allowed.
    """
    if not isinstance(by, str) or (by in RESERVED_APPROVERS and by != AUTO_APPROVER):
        raise ApprovalError(f"{action} needs a human id, got {by!r}")
    if by != by.strip():  # " agent " must not slip past the reserved names
        raise ApprovalError(f"{action} needs an id without surrounding spaces, got {by!r}")
    if not by.isprintable():  # a newline would reach the brief's stage log
        raise ApprovalError(f"{action} needs an id without control characters, got {by!r}")
    if by == AUTO_APPROVER:
        if not allow_auto:
            raise ApprovalError(f"{action} cannot be done by 'auto'")
        if not auto_approve_enabled():
            raise ApprovalError(f"'auto' may approve only when {AUTO_APPROVE_ENV}=1")
