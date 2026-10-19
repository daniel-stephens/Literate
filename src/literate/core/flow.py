"""The project flow: the stage machine plus everything an approval triggers (SPEC §3).

:class:`ProjectFlow` is the one object the CLI and the API drive. Transitions are still decided by
the :class:`~literate.core.machine.StageMachine` alone, so SPEC §2 rule 1 lives in one place; the
flow adds what else must happen around them: the brief gets a new version after every approval
(rule 6), with an ``events.jsonl`` record of success or failure. It never approves on its own.
"""

from __future__ import annotations

from pathlib import Path

from literate.core.brief import BriefUpdate, append_stage_section, initial_brief
from literate.core.machine import StageMachine
from literate.core.models import Event
from literate.core.store import ProjectStore

FLOW_ACTOR = "literate-flow"
"""The ``by`` on the project-creation transitions the flow makes itself (never approvals)."""

BRIEF_UPDATED = "brief.updated"
BRIEF_FAILED = "brief.failed"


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

        Raises:
            TransitionError: the machine refused; nothing is written.
        """
        self._machine.approve(checkpoint, by=by)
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
