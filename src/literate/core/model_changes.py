"""When the model behind a name changes partway through a review (SPEC §7, H13-12).

A review asks a provider for a model by name (``gpt-4o-mini``); the provider answers with the
dated model it ran (``gpt-4o-mini-2024-07-18``), and it may move the name to a newer model at any
time. Decisions and answers made before and after such a move come from different models, which
the methods section of a paper has to say. Each cost record holds both names
(``requested_model`` and ``model``), so the changes can be read from the cost log:
:func:`model_changes` finds them, and the status, the Methods export and the web UI show them.

A change of the name itself (a person choosing another model) is not one of these: it is a
decision, and both names are in the cost log. Records from before H13-12 hold no requested name
and are left out, as are runtimes that report no model of their own.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.models import CostRecord


class ModelChange(BaseModel):
    """One move of a model name to another model, seen between two calls."""

    model_config = ConfigDict(frozen=True)

    runtime: str
    name: str
    """The model name the review asked for."""
    before: str
    """The model the provider ran for that name up to the change."""
    after: str
    time: datetime
    """When the first call answered by ``after`` was recorded."""
    stage: str | None = None
    """The stage that first call belonged to."""
    calls_before: int
    """Calls answered by ``before`` under this name since the review began, or since the change
    before this one."""

    @property
    def message(self) -> str:
        """The change as a sentence for a person."""
        stage = f", during {self.stage}" if self.stage else ""
        calls = "1 call" if self.calls_before == 1 else f"{self.calls_before} calls"
        return (
            f"The model behind `{self.name}` ({self.runtime}) changed from `{self.before}` to "
            f"`{self.after}` on {self.time.date().isoformat()}{stage}, after {calls}. Work done "
            "before and after comes from different models."
        )


def model_changes(costs: Iterable[CostRecord]) -> list[ModelChange]:
    """Every change of the model behind a requested name, in the order of ``costs`` (the cost
    log's own order). A name that goes back to an earlier model is a change again."""
    last: dict[tuple[str, str], tuple[str, int]] = {}  # (runtime, name) → (model, calls on it)
    changes = []
    for record in costs:
        if not record.requested_model:
            continue
        key = (record.runtime, record.requested_model)
        model, calls = last.get(key, (record.model, 0))
        if model != record.model:
            changes.append(
                ModelChange(
                    runtime=record.runtime,
                    name=record.requested_model,
                    before=model,
                    after=record.model,
                    time=record.time,
                    stage=record.stage,
                    calls_before=calls,
                )
            )
            calls = 0
        last[key] = (record.model, calls + 1)
    return changes


SHOWN = 3
"""How many changes a person is shown at once: a provider moving a name step by step can answer
with the old and the new model in turn for a while, and each turn is a change."""


def model_change_lines(changes: list[ModelChange], shown: int = SHOWN) -> list[str]:
    """The latest ``shown`` changes as sentences, newest last, after a line counting the earlier
    ones when there are more (the JSON facts and ``methods.md`` list them all)."""
    earlier = len(changes) - shown
    if earlier <= 0:
        return [change.message for change in changes]
    count = "1 earlier change is" if earlier == 1 else f"{earlier} earlier changes are"
    return [
        f"{count} listed by `literate status --json` and in methods.md.",
        *(change.message for change in changes[-shown:]),
    ]


def model_change_facts(costs: Iterable[CostRecord]) -> list[dict[str, object]]:
    """:func:`model_changes` as JSON facts, each with its ``message``."""
    return [{**c.model_dump(mode="json"), "message": c.message} for c in model_changes(costs)]
