"""A local LLM through its OpenAI-compatible API: Ollama, LM Studio, vLLM, llama.cpp and the like.

The OpenAI adapter's tool-use loop, pointed at the person's own server. A key is optional (most
local servers ignore it) and the calls cost nothing, so the cost tracker records them at $0 while
still counting tokens. The address is as the Literate server sees it, so ``localhost`` is the
machine the server (or its worker) runs on.
"""

from __future__ import annotations

import os
from typing import Any

import openai

from literate.runtime.base import AgentResult, AgentTask, RuntimeConfigError, ToolExecutor
from literate.runtime.cost import CostTracker
from literate.runtime.openai_adapter import OpenAIRuntime

BASE_URL_ENV = "LITERATE_LOCAL_BASE_URL"
MODEL_ENV = "LITERATE_LOCAL_MODEL"
API_KEY_ENV = "LITERATE_LOCAL_API_KEY"
DEFAULT_BASE_URL = "http://localhost:11434/v1"
"""Ollama's OpenAI-compatible endpoint, the most common local server."""


def base_url_from_env() -> str:
    """The server default address: ``$LITERATE_LOCAL_BASE_URL``, else Ollama's."""
    return (os.environ.get(BASE_URL_ENV) or "").strip() or DEFAULT_BASE_URL


class LocalRuntime(OpenAIRuntime):
    """Runs an :class:`AgentTask` on a local OpenAI-compatible server, at no cost."""

    name = "local"

    def __init__(
        self,
        tracker: CostTracker,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        client: Any = None,
        free: bool = True,
        server_key: bool = True,
        **options: Any,
    ) -> None:
        """Build the runtime.

        Args:
            tracker: Records every call (at $0) and enforces the budget.
            base_url: The server's OpenAI-compatible address; else :func:`base_url_from_env`.
            model: The model to run; else ``$LITERATE_LOCAL_MODEL``. Required: local servers
                have no default model.
            api_key: Else ``$LITERATE_LOCAL_API_KEY`` when the address is the server's default
                (never sent to another address); a placeholder otherwise.
            client: A stand-in client for tests.
            free: Whether its calls cost nothing; ``False`` for a person's priced OpenAI-compatible
                connection (H13-6a), whose calls the tracker prices.
            server_key: Whether ``$LITERATE_LOCAL_API_KEY`` may be sent at all; ``False`` for a
                person's model connection, which sends only its own key (#990).
            options: Retry settings, as for :class:`OpenAIRuntime`.

        Raises:
            RuntimeConfigError: No model was named.
        """
        chosen = (model or os.environ.get(MODEL_ENV) or "").strip()
        if not chosen:
            raise RuntimeConfigError(
                f"no local model chosen: pick one for the review or set {MODEL_ENV}"
            )
        self.free = free
        self.base_url = (base_url or "").strip() or base_url_from_env()
        if client is None:
            # the server's own key goes only to the server's own default address, and never to a
            # person's model connection (server_key=False, #990), whatever its address
            own = server_key and self.base_url.rstrip("/") == base_url_from_env().rstrip("/")
            key = api_key or (os.environ.get(API_KEY_ENV) if own else None) or "local"
            client = openai.OpenAI(base_url=self.base_url, api_key=key, max_retries=0)
        super().__init__(tracker, client=client, model=chosen, **options)

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run the OpenAI loop; a free model (the person's own machine) costs nothing."""
        if self.free:
            self._tracker.charge_nothing_for(self.name)
        return super().run(task, tools)
