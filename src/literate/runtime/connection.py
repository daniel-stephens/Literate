"""A person's own model connection, as the code outside the database sees it (H13-6a, SPEC §7 H13).

The server keeps connections (``literate_server.connections``), their keys encrypted, and turns a
row into a :class:`ModelConnection` (without its key, except for a run). Each kind runs on an
existing adapter: the ``openai`` and ``anthropic`` runtimes with the person's key, and the
``local`` runtime (an OpenAI-compatible server, Ollama among them) with its address.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Kind = Literal["openai", "openai-compatible", "anthropic"]
KINDS: tuple[str, ...] = ("openai", "openai-compatible", "anthropic")
RUNTIME_OF: dict[str, str] = {"openai": "openai", "anthropic": "anthropic"}
"""The runtime of each kind; ``openai-compatible`` runs on ``local``."""


@dataclass(frozen=True)
class ModelConnection:
    """What a run needs of a connection. ``api_key`` is set only for a run and never printed."""

    name: str
    kind: str
    model: str
    host: str
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)
    price_in: float | None = None
    """USD per million input tokens; ``None`` with ``price_out`` ``None``: unpriced."""
    price_out: float | None = None
    local: bool = False
    """The address is one the server's admin lists as a model server of the organisation's own
    (``LITERATE_MODEL_HOSTS``): with no prices, its calls cost nothing."""

    @property
    def runtime(self) -> str:
        """The runtime it runs on."""
        return RUNTIME_OF.get(self.kind, "local")

    @property
    def priced(self) -> bool:
        """Whether it has its own prices."""
        return self.price_in is not None and self.price_out is not None

    @property
    def free(self) -> bool:
        """Whether its calls cost nothing: priced at zero, or an unpriced local model server."""
        if self.priced:
            return self.price_in == 0 and self.price_out == 0
        return self.kind == "openai-compatible" and self.local
