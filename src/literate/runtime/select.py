"""Pick a runtime by name: ``--runtime`` on the CLI or ``LITERATE_RUNTIME``, default ``openai``."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker

RUNTIME_ENV = "LITERATE_RUNTIME"
DEFAULT_RUNTIME = "openai"
RUNTIME_NAMES = ("openai", "anthropic", "local", "claude_agent_sdk", "codex", "fake")
"""The runtime adapters (SPEC §3.4)."""


SERVER_MODELS_ENV = "LITERATE_SERVER_MODELS"
"""``off``: the server runs no model of its own; every run uses the review's model connection,
on its owner's key (#990). ``on`` (the default) also offers the server's own runtimes."""


def server_models_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the server may run its own runtimes (``LITERATE_SERVER_MODELS``, default on).

    Raises:
        ValueError: the setting is neither on nor off.
    """
    value = (os.environ if environ is None else environ).get(SERVER_MODELS_ENV, "").strip()
    if value.lower() in ("", "on", "1", "true", "yes"):
        return True
    if value.lower() in ("off", "0", "false", "no"):
        return False
    raise ValueError(f"{SERVER_MODELS_ENV} must be on or off, not {value!r}")


def runtime_name_from_env() -> str:
    """The runtime named by ``LITERATE_RUNTIME`` (default ``openai``).

    Raises:
        ValueError: The name is not one of :data:`RUNTIME_NAMES`.
    """
    name = os.environ.get(RUNTIME_ENV, "").strip() or DEFAULT_RUNTIME
    if name not in RUNTIME_NAMES:
        raise ValueError(f"{RUNTIME_ENV}={name!r} is not one of {RUNTIME_NAMES}")
    return name


def make_runtime(name: str, tracker: CostTracker, **options: Any) -> AgentRuntime:
    """Build the runtime called ``name``; ``options`` go to its constructor.

    ``fake`` needs ``script=`` (tests) or the script file ``LITERATE_FAKE_SCRIPT`` names (browser
    tests); with neither it refuses to start, so no server runs on it by accident. ``openai`` and
    ``anthropic`` accept ``client=``, ``api_key=``, ``model=`` and the retry settings. Vendor
    modules are imported lazily so selecting ``fake`` never imports a SDK.

    Raises:
        ValueError: Unknown runtime name.
        RuntimeConfigError: The runtime cannot be built (no API key, no fake script).
    """
    if name == "openai":
        from literate.runtime.openai_adapter import OpenAIRuntime

        return OpenAIRuntime(tracker, **options)
    if name == "local":
        from literate.runtime.local_adapter import LocalRuntime

        return LocalRuntime(tracker, **options)
    if name == "anthropic":
        from literate.runtime.anthropic_adapter import AnthropicRuntime

        return AnthropicRuntime(tracker, **options)
    if name == "claude_agent_sdk":
        from literate.runtime.claude_agent_sdk_adapter import ClaudeAgentSdkRuntime

        return ClaudeAgentSdkRuntime(tracker, **options)
    if name == "codex":
        from literate.runtime.codex_adapter import CodexRuntime

        return CodexRuntime(tracker, **options)
    if name == "fake":
        if "script" not in options:  # a server: only with LITERATE_FAKE_SCRIPT (browser tests)
            from literate.runtime.scripted import ScriptedRuntime

            if options:
                raise RuntimeConfigError(
                    f"the scripted fake runtime takes no options, got {sorted(options)}"
                )
            return ScriptedRuntime(tracker)
        from literate.runtime.fake import FakeRuntime

        return FakeRuntime(options.pop("script"), tracker, **options)
    raise ValueError(f"unknown runtime {name!r}; expected one of {RUNTIME_NAMES}")
