"""A connection row as the rest of the code sees it (H13-6a): never with its key unless asked."""

from __future__ import annotations

from literate.runtime.connection import ModelConnection
from literate_server.connections.address import allowed_hosts, host_of
from literate_server.connections.models import ModelConnection as Row


def as_connection(row: Row, key: str | None = None) -> ModelConnection:
    """``row`` as a run sees it, with ``key`` (``None`` for an estimate or a listing)."""
    host = (
        host_of(row.base_url)
        if row.base_url
        else {
            "openai": "api.openai.com",
            "anthropic": "api.anthropic.com",
        }.get(row.kind, "")
    )
    return ModelConnection(
        name=row.name,
        kind=row.kind,
        model=row.model,
        host=host,
        base_url=row.base_url or None,
        api_key=key,
        price_in=row.price_in,
        price_out=row.price_out,
        local=row.kind == "openai-compatible" and host in allowed_hosts(),
    )
