"""A script file for the ``fake`` runtime, so a server can run with no LLM (browser tests, H9-3).

The file named by ``LITERATE_FAKE_SCRIPT`` is a JSON list of rules, each
``{"stage": "filter", "contains": ["text", ...], "output": {...}}``. An agent run is answered with
the ``output`` of the first rule for its stage whose ``contains`` texts are all found in the run's
messages; a run no rule matches fails with a recorded reason, like an API error. Without the
variable the ``fake`` runtime cannot be built outside the tests that hand it a script, so it is
never selected by accident.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import Field

from literate.runtime.base import (
    AgentResult,
    AgentTask,
    RuntimeConfigError,
    RuntimeModel,
    ToolExecutor,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn

SCRIPT_ENV = "LITERATE_FAKE_SCRIPT"


class Rule(RuntimeModel):
    """One scripted answer: the runs it answers, and the agent's output for them."""

    stage: str | None = None
    """The stage of the runs this rule answers (``None``: any stage)."""
    contains: list[str] = Field(default_factory=list)
    """Texts the run's messages must all contain."""
    output: Any


def script_reason() -> str | None:
    """Why the ``fake`` runtime cannot start from the environment (``None`` when it can): the
    variable is not set, or the file it names is missing or not a list of rules."""
    if not os.environ.get(SCRIPT_ENV, "").strip():
        return f"{SCRIPT_ENV} is not set"
    try:
        _read(Path(os.environ[SCRIPT_ENV].strip()))
    except RuntimeConfigError as exc:
        return str(exc)
    return None


def _read(path: Path) -> list[Rule]:
    try:
        return [Rule.model_validate(item) for item in json.loads(path.read_text("utf-8"))]
    except (OSError, ValueError, TypeError) as exc:  # ValidationError is a ValueError
        raise RuntimeConfigError(f"cannot read the fake script {path}: {exc}") from exc


def load_rules() -> tuple[Path, list[Rule]]:
    """The rules in the file ``LITERATE_FAKE_SCRIPT`` names, and its path.

    Raises:
        RuntimeConfigError: The variable is not set, or the file is missing or not a rule list.
    """
    if not os.environ.get(SCRIPT_ENV, "").strip():
        raise RuntimeConfigError(f"the fake runtime only plays a script: {SCRIPT_ENV} is not set")
    path = Path(os.environ[SCRIPT_ENV].strip())
    return path, _read(path)


class ScriptedRuntime:
    """The ``fake`` runtime on a script file: each run gets its first matching rule's output."""

    name = "fake"

    def __init__(self, tracker: CostTracker) -> None:
        self._tracker = tracker
        self._path, self._rules = load_rules()

    def _turn(self, task: AgentTask) -> FakeTurn:
        text = "\n".join(m.content for m in task.messages)
        for rule in self._rules:
            if rule.stage in (None, task.stage) and all(part in text for part in rule.contains):
                return FakeTurn.final(rule.output)
        return FakeTurn.failure(f"no rule in {self._path.name} matches this {task.stage} run")

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Answer ``task`` from the script, through the fake runtime's loop, checks and costs."""
        return FakeRuntime(lambda messages: self._turn(task), self._tracker).run(task, tools)
