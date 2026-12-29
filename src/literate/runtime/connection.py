"""A person's own model connection, as a run uses it (H13-6a, SPEC §7 H13).

The server keeps connections (``literate_server.connections``), their keys encrypted; a review's
config names one by id, and the server turns it into a :class:`ModelConnection` for a run (with
the key) or for an estimate (without). This module only maps it onto the existing adapters: the
``openai`` and ``anthropic`` runtimes with the person's key, and the ``local`` runtime (an
OpenAI-compatible server, Ollama among them) with its address.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from literate.core.store_api import Store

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

    def prices(self) -> dict[str, tuple[float, float]]:
        """The tracker's price-table entry for its model (empty when unpriced)."""
        if self.price_in is None or self.price_out is None:
            return {}
        return {self.model: (self.price_in, self.price_out)}

    def options(self) -> dict[str, Any]:
        """The runtime's constructor options: the model and key, and the address of a local one.

        The key is passed even when ``None`` for ``local`` (which then sends a placeholder); the
        server refuses an ``openai`` or ``anthropic`` connection without one, so the server's own
        key is never used for it. A run checks both again (#990): it never falls back to a server
        key or the server's default local address.

        Raises:
            ValueError: a local connection without an address, or another without a key.
        """
        if self.runtime == "local" and not self.base_url:
            raise ValueError(
                f"the connection {self.name!r} has no address; edit it under Model connections"
            )
        if self.runtime != "local" and not self.api_key:
            raise ValueError(
                f"the connection {self.name!r} has no key; add one under Model connections"
            )
        options: dict[str, Any] = {"model": self.model, "api_key": self.api_key}
        if self.runtime == "local":
            options.update(base_url=self.base_url, free=self.free, server_key=False)
        return options


ConnectionFor = Callable[[Store, int, bool], ModelConnection]
"""``(store, connection id, with_key) -> connection``: the server's lookup of the connection a
review's config names, the key decrypted only when ``with_key`` (a run, not an estimate).
Raises ``ValueError`` with a message for the person when it cannot be used."""
