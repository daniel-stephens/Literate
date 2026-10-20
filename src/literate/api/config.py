"""What this server can run with: runtimes, models, budget and database connectors.

Read-only and secret-free: it says whether a key is set and which variable to set, never a value.
Settings that come from the environment are changed on the server, not through the API.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from collections.abc import Callable
from typing import Any

from literate.connectors.base import FACTORIES, available_connectors
from literate.core.machine import auto_approve_enabled
from literate.runtime import (
    anthropic_adapter,
    claude_agent_sdk_adapter,
    codex_adapter,
    openai_adapter,
)
from literate.runtime.cost import BUDGET_ENV, budget_from_env
from literate.runtime.select import RUNTIME_ENV, RUNTIME_NAMES, runtime_name_from_env

Which = Callable[[str], str | None]
"""Finds a program on ``PATH`` (:func:`shutil.which`); tests pass their own."""

HasModule = Callable[[str], bool]
"""Whether a Python package can be imported; tests pass their own."""


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _key_reason(variable: str) -> str | None:
    return None if (os.environ.get(variable) or "").strip() else f"{variable} is not set"


def _runtime(name: str, which: Which, has_module: HasModule) -> dict[str, Any]:
    """One runtime: its default model, the variable that sets it, and why it cannot start."""
    model_env: str | None = None
    if name == "openai":
        model_env = openai_adapter.MODEL_ENV
        model = os.environ.get(model_env) or openai_adapter.DEFAULT_MODEL
        reason = _key_reason(openai_adapter.API_KEY_ENV)
    elif name == "anthropic":
        model_env = anthropic_adapter.MODEL_ENV
        model = os.environ.get(model_env) or anthropic_adapter.DEFAULT_MODEL
        reason = _key_reason(anthropic_adapter.API_KEY_ENV)
    elif name == "claude_agent_sdk":
        model = claude_agent_sdk_adapter.DEFAULT_MODEL
        installed = has_module("claude_agent_sdk")
        reason = None if installed else "the claude-agent-sdk package is not installed"
    elif name == "codex":
        model = codex_adapter.DEFAULT_MODEL
        reason = None if which("codex") is not None else "the codex CLI is not on PATH"
    else:  # fake: scripted, for tests
        model, reason = None, None
    return {
        "name": name,
        "default_model": model,
        "model_env": model_env,
        "ready": reason is None,
        "reason": reason,
    }


def server_config(
    which: Which = shutil.which, has_module: HasModule = _has_module
) -> dict[str, Any]:
    """The facts behind ``GET /config``, read from the server's environment.

    A setting the environment gets wrong (an unknown ``LITERATE_RUNTIME``, a bad budget) is
    reported in ``problems`` rather than raised, so the page can say what to fix.
    """
    problems: list[str] = []
    try:
        default_runtime: str | None = runtime_name_from_env()
    except ValueError as exc:
        default_runtime = None
        problems.append(str(exc))
    try:
        budget: float | None = budget_from_env()
    except ValueError as exc:
        budget = None
        problems.append(str(exc))

    try:
        ready, skipped = available_connectors()
    except Exception as exc:  # a broken connector factory: say so, never a 500 for the page
        ready, skipped = {}, {name: "could not be checked" for name in FACTORIES}
        problems.append(f"the databases could not be checked: {type(exc).__name__}: {exc}")
    for connector in ready.values():
        connector.close()  # only asked whether they could run

    return {
        "runtimes": [_runtime(name, which, has_module) for name in RUNTIME_NAMES],
        "default_runtime": default_runtime,
        "runtime_env": RUNTIME_ENV,
        "budget_usd": budget,
        "budget_env": BUDGET_ENV,
        "auto_approve": auto_approve_enabled(),
        "connectors": [
            {"name": name, "ready": name in ready, "reason": skipped.get(name)}
            for name in FACTORIES
        ],
        "problems": problems,
    }
