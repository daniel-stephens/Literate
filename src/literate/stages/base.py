"""What every stage agent shares: building the :class:`AgentTask` for one call (SPEC §3.4, rule 6).

:func:`build_task` puts the latest brief and the checkpoint's send-back notes into the system
prompt, offers exactly the checkpoint's allowed tools, and sets the budget from the cost tracker.
Stage modules call it and hand the result to a runtime; they never import a vendor SDK (rule 7).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import Any

from literate.core.brief import BriefMissingError
from literate.core.machine import StageMachine
from literate.core.models import Event
from literate.core.store_api import Store
from literate.runtime.base import (
    AgentResult,
    AgentRuntime,
    AgentTask,
    Message,
    ToolExecutor,
    redact_secrets,
)
from literate.runtime.cost import CostTracker
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext, ToolRegistry

BRIEF_HEADING = "# Project brief"
NOTES_HEADING = "# Notes from the reviewer"


def build_task(
    store: Store,
    checkpoint: str,
    system: str,
    tracker: CostTracker,
    *,
    messages: Sequence[Message] = (),
    output_schema: dict[str, Any] | None = None,
    output_rules: dict[str, Any] | None = None,
    registry: ToolRegistry | None = None,
    model: str | None = None,
    max_turns: int = 10,
    max_output_tokens: int = 4096,
    seed: int | None = None,
    by: str = "agent",
    send_back_notes: bool = True,
    withheld: Collection[str] = (),
) -> tuple[AgentTask, StageTools]:
    """The task for one agent call at ``checkpoint`` and the tool executor to run it with.

    The system prompt is ``system``, then the latest brief under ``# Project brief (vN)``, then
    every send-back note for the checkpoint under ``# Notes from the reviewer`` (oldest first),
    when there are any. Tools are the checkpoint's allowlist, restricted to what the registry
    implements. The task's budget is what the tracker has left.

    ``send_back_notes=False`` leaves the checkpoint's notes out, for an agent that works at the
    checkpoint but is not its drafter (the criteria trial at ``scoping``, H7-2a). ``withheld`` are
    papers whose text the tools do not give this agent (``ToolContext.withheld``).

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
    notes = StageMachine(store).send_back_notes(checkpoint) if send_back_notes else []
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
            withheld=frozenset(withheld),
        ),
    )
    task = AgentTask(
        system="\n\n".join(parts) + "\n",
        messages=list(messages),
        tools=tools.specs(),
        output_schema=output_schema,
        output_rules=output_rules,
        model=model,
        max_turns=max_turns,
        max_output_tokens=max_output_tokens,
        budget_remaining_usd=max(0.0, tracker.remaining()),
        stage=checkpoint,
        protocol_version=store.meta.protocol_version,
        seed=seed,
    )
    return task, tools


AGENT_RUN = "agent.run"
"""The event every agent run leaves, whatever its outcome."""


def run_agent(
    runtime: AgentRuntime, task: AgentTask, tools: ToolExecutor, tracker: CostTracker
) -> tuple[AgentResult, bool]:
    """Run ``task``; an exception from the runtime becomes an ``error`` result, never a crash.

    Returns:
        The result and whether its turns and tokens are known: after an exception they are lost,
        while its cost is what the tracker recorded during the run.
    """
    spent_before = tracker.spent_usd
    try:
        return runtime.run(task, tools), True
    except Exception as exc:  # a runtime bug must still leave a recorded failure
        return (
            AgentResult(
                model=task.model or "unknown",
                runtime=getattr(runtime, "name", "unknown"),
                stop_reason="error",
                error=redact_secrets(f"runtime raised {type(exc).__name__}: {exc}"),
                cost_usd=max(0.0, tracker.spent_usd - spent_before),
            ),
            False,
        )


def record_agent_run(
    store: Store, stage: str, by: str, result: AgentResult, *, usage_known: bool = True
) -> None:
    """Append the ``agent.run`` event: runtime, model, stop reason, turns, tokens, cost, error."""
    store.append(
        "events",
        Event(
            kind=AGENT_RUN,
            stage=stage,
            by=by,
            data={
                "runtime": result.runtime,
                "model": result.model,
                "stop_reason": result.stop_reason,
                "turns": result.turns,
                "tool_calls": len(result.trace),
                "tokens_in": result.usage.tokens_in,
                "tokens_out": result.usage.tokens_out,
                "cost_usd": result.cost_usd,
                "error": result.error,
                "usage_known": usage_known,
            },
        ),
    )


_DATA_TAG = re.compile(r"<(/?)\s*(papers?|report|written)\s*>", re.IGNORECASE)


def data_text(text: str) -> str:
    """``text`` safe to put inside a data block: any ``<paper>``, ``<papers>``, ``<report>`` or
    ``<written>`` tag in it (opening or closing, any case or spacing) is neutralised, so it cannot
    end the block.

    Tags with attributes (``<papers x>``) and the ``< /papers>`` form are left as they are on
    purpose: they cannot close a block, and the second is what the substitution writes."""
    return _DATA_TAG.sub(lambda m: f"< {m.group(1)}{m.group(2)}>", text)
