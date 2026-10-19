"""The project flow: the stage machine plus everything an approval triggers (SPEC §3).

:class:`ProjectFlow` is the one object the CLI and the API drive. Transitions are still decided by
the :class:`~literate.core.machine.StageMachine` alone, so SPEC §2 rule 1 lives in one place; the
flow adds what else must happen around them: the brief gets a new version after every approval
(rule 6), with an ``events.jsonl`` record of success or failure. It never approves on its own.
"""

from __future__ import annotations

import logging
from pathlib import Path

from literate.core.brief import (
    HEADINGS,
    BriefUpdate,
    append_stage_section,
    initial_brief,
    replace_section,
    review_question_body,
)
from literate.core.machine import StageMachine, TransitionError, require_human
from literate.core.models import Event
from literate.core.protocol import Protocol, ProtocolError, protocol_from_yaml, protocol_to_yaml
from literate.core.store import ProjectStore

_log = logging.getLogger(__name__)

FLOW_ACTOR = "literate-flow"
"""The ``by`` on the project-creation transitions the flow makes itself (never approvals)."""

BRIEF_UPDATED = "brief.updated"
BRIEF_FAILED = "brief.failed"
PROTOCOL_ADOPTED = "protocol.adopted"
PROTOCOL_FAILED = "protocol.failed"
PROTOCOL_EDITED = "protocol.edited"
PROTOCOL_CHECKPOINT = "scoping"
"""Approving this checkpoint adopts the latest protocol version for the project."""


class ProjectFlow:
    """A project's store and stage machine, with the brief kept in step with approvals."""

    def __init__(self, store: ProjectStore) -> None:
        self._store = store
        self._machine = StageMachine(store)

    @classmethod
    def create(
        cls,
        root: Path,
        slug: str,
        name: str,
        review_type: str,
        settings_bundle: str | None = None,
        *,
        by: str = FLOW_ACTOR,
    ) -> ProjectFlow:
        """Create a project, write brief v1 and submit the ``project`` checkpoint for approval."""
        store = ProjectStore.create(root, slug, name, review_type, settings_bundle)
        store.write_version("brief", initial_brief(store.meta, store.settings))
        flow = cls(store)
        flow._machine.start_drafting("project", by=by)
        flow._machine.submit(
            "project",
            summary=f"{name}: {review_type} review with the {store.meta.settings_bundle} bundle",
            by=by,
        )
        return flow

    @classmethod
    def open(cls, root: Path, slug: str) -> ProjectFlow:
        """Open an existing project."""
        return cls(ProjectStore.open(root, slug))

    @property
    def store(self) -> ProjectStore:
        """The project's store."""
        return self._store

    @property
    def machine(self) -> StageMachine:
        """The stage machine (read its state here; drive it through the flow)."""
        return self._machine

    # ---- transitions ---------------------------------------------------------------------------

    def start_drafting(self, checkpoint: str, by: str = "agent") -> None:
        """See :meth:`StageMachine.start_drafting`."""
        self._machine.start_drafting(checkpoint, by=by)

    def submit(self, checkpoint: str, summary: str = "", by: str = "agent") -> None:
        """See :meth:`StageMachine.submit`."""
        self._machine.submit(checkpoint, summary=summary, by=by)

    def send_back(self, checkpoint: str, note: str, by: str) -> None:
        """See :meth:`StageMachine.send_back`."""
        self._machine.send_back(checkpoint, note, by=by)

    def fail(self, checkpoint: str, reason: str, by: str = "agent") -> None:
        """See :meth:`StageMachine.fail`."""
        self._machine.fail(checkpoint, reason, by=by)

    def approve(self, checkpoint: str, by: str, summary: str | None = None) -> int | None:
        """Approve ``checkpoint`` (the machine decides), then record it in the brief.

        Returns:
            The new brief version, or ``None`` if the brief could not be written; that failure is
            recorded as a ``brief.failed`` event and never hides the approval, which stands.

        Approving ``scoping`` also adopts the latest protocol version: ``project.yaml`` gets its
        ``protocol_version``, a ``protocol.adopted`` event is recorded, and the brief's
        ``Review question`` section shows it.

        Raises:
            TransitionError: the machine refused, or ``scoping`` has no readable protocol to adopt;
                nothing is written.
        """
        adopted = self._protocol_to_adopt(checkpoint)
        self._machine.approve(checkpoint, by=by)
        if adopted is not None:
            number, _ = adopted
            try:
                self._store.update_meta(protocol_version=number)
            except Exception as exc:  # recorded, never silent; the approval already stands
                self._store.append(
                    "events",
                    Event(
                        kind=PROTOCOL_FAILED,
                        stage=checkpoint,
                        by=by,
                        data={"version": number, "error": f"{type(exc).__name__}: {exc}"},
                    ),
                )
                adopted = None  # the brief must not show a protocol the project did not adopt
            else:
                try:
                    self._store.append(
                        "events",
                        Event(
                            kind=PROTOCOL_ADOPTED, stage=checkpoint, by=by, data={"version": number}
                        ),
                    )
                except Exception:  # project.yaml holds the adoption; only its event is missing
                    _log.exception("protocol v%s adopted but its event was not recorded", number)
        update = BriefUpdate(
            checkpoint=checkpoint,
            by=by,
            summary=summary if summary is not None else f"{checkpoint} approved",
            protocol_version=self._store.meta.protocol_version,
        )
        try:
            latest = self._store.read_latest("brief")
            recreated = latest is None  # recorded below; never a silent repair
            text = latest[1] if latest else initial_brief(self._store.meta, self._store.settings)
            if adopted is not None:
                text = replace_section(text, HEADINGS[1], review_question_body(*adopted))
            version = self._store.write_version("brief", append_stage_section(text, update))
        except Exception as exc:  # recorded, never silent; the approval already stands
            self._store.append(
                "events",
                Event(
                    kind=BRIEF_FAILED,
                    stage=checkpoint,
                    by=by,
                    data={"error": f"{type(exc).__name__}: {exc}"},
                ),
            )
            return None
        self._store.append(
            "events",
            Event(
                kind=BRIEF_UPDATED,
                stage=checkpoint,
                by=by,
                data={"version": version, "summary": update.summary, "recreated": recreated},
            ),
        )
        return version

    def edit_protocol(self, text: str, by: str) -> int:
        """Replace the scoping draft with a person's edited protocol; returns the new version.

        Only while ``scoping`` awaits review: the person edits, then approves or sends back. The
        text must parse as a :class:`Protocol`; it is stored in canonical form (YAML comments are
        not kept) and a ``protocol.edited`` event records who edited it.

        Raises:
            ApprovalError: ``by`` is not a human id.
            TransitionError: ``scoping`` is not awaiting review.
            ProtocolError: the text is not a valid protocol. Nothing is written in any case.
        """
        require_human(by, "edit")
        machine = self._machine
        if machine.current_checkpoint != PROTOCOL_CHECKPOINT or machine.status != "awaiting_review":
            raise TransitionError(
                f"the protocol can be edited only while {PROTOCOL_CHECKPOINT} awaits review; "
                f"the project is at {machine.current_checkpoint} ({machine.status})"
            )
        protocol = protocol_from_yaml(text)
        version = self._store.write_version("protocol", protocol_to_yaml(protocol))
        self._store.append(
            "events",
            Event(
                kind=PROTOCOL_EDITED, stage=PROTOCOL_CHECKPOINT, by=by, data={"version": version}
            ),
        )
        return version

    def _protocol_to_adopt(self, checkpoint: str) -> tuple[int, Protocol] | None:
        """The latest protocol when approving ``scoping`` is due; ``None`` for other approvals."""
        machine = self._machine
        if (
            checkpoint != PROTOCOL_CHECKPOINT
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return None  # nothing to adopt, or the machine will refuse with its own reason
        latest = self._store.read_latest("protocol")
        if latest is None:
            raise TransitionError("scoping has no protocol to approve; run the scoping agent first")
        number, text = latest
        try:
            return number, protocol_from_yaml(text)
        except ProtocolError as exc:
            raise TransitionError(f"protocol v{number} cannot be approved: {exc}") from exc
