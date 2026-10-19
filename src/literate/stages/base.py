"""What every stage agent shares: building the :class:`AgentTask` for one call (SPEC §3.4, rule 6).

:func:`build_task` puts the latest brief and the checkpoint's send-back notes into the system
prompt, offers exactly the checkpoint's allowed tools, and sets the budget from the cost tracker.
Stage modules call it and hand the result to a runtime; they never import a vendor SDK (rule 7).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from literate.core.brief import BriefMissingError
from literate.core.machine import StageMachine
from literate.core.store import ProjectStore
from literate.runtime.base import AgentTask, Message
from literate.runtime.cost import CostTracker
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext, ToolRegistry

BRIEF_HEADING = "# Project brief"
NOTES_HEADING = "# Notes from the reviewer"


def build_task(
    store: ProjectStore,
    checkpoint: str,
    system: str,
    tracker: CostTracker,
    *,
    messages: Sequence[Message] = (),
    output_schema: dict[str, Any] | None = None,
    registry: ToolRegistry | None = None,
    model: str | None = None,
    max_turns: int = 10,
    max_output_tokens: int = 4096,
    seed: int | None = None,
    by: str = "agent",
) -> tuple[AgentTask, StageTools]:
    """The task for one agent call at ``checkpoint`` and the tool executor to run it with.

    The system prompt is ``system``, then the latest brief under ``# Project brief (vN)``, then
    every send-back note for the checkpoint under ``# Notes from the reviewer`` (oldest first),
    when there are any. Tools are the checkpoint's allowlist, restricted to what the registry
    implements. The task's budget is what the tracker has left.

    Raises:
        BriefMissingError: the project has no brief.
        ValueError: ``checkpoint`` has no tool allowlist.
    """
    latest = store.read_latest("brief")
    if latest is None:
        raise BriefMissingError(
            f"project {store.slug!r} has no brief; create it before an agent call"
        )
    version, brief = latest
    parts = [system.rstrip(), f"{BRIEF_HEADING} (v{version})", brief.rstrip()]
    notes = StageMachine(store).send_back_notes(checkpoint)
    if notes:
        parts.append(NOTES_HEADING)
        parts.extend(f"- {note}" for note in notes)
    tools = StageTools(
        registry if registry is not None else default_registry(),
        ToolContext(
            store=store,
            checkpoint=checkpoint,
            protocol_version=store.meta.protocol_version,
            by=by,
        ),
    )
    task = AgentTask(
        system="\n\n".join(parts) + "\n",
        messages=list(messages),
        tools=tools.specs(),
        output_schema=output_schema,
        model=model,
        max_turns=max_turns,
        max_output_tokens=max_output_tokens,
        budget_remaining_usd=max(0.0, tracker.remaining()),
        stage=checkpoint,
        protocol_version=store.meta.protocol_version,
        seed=seed,
    )
    return task, tools
