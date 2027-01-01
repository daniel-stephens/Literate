"""The server's :data:`~literate.runtime.connection.ConnectionFor`: the connection a review's config
names, as a run or an estimate uses it (H13-6a)."""

from __future__ import annotations

from literate.core.store_api import Store
from literate.runtime.connection import ModelConnection
from literate_server.connections import secret
from literate_server.connections.address import allowed_hosts, check_address, host_of
from literate_server.connections.models import ModelConnection as Row
from literate_server.members import OWNER, role_of

GONE = (
    "This model connection no longer exists, or its owner no longer owns the project: choose"
    " another connection."
)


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


def connection_for(store: Store, connection_id: int, with_key: bool) -> ModelConnection:
    """The connection ``connection_id`` for a run on ``store`` (``with_key``) or its estimate.

    It must still belong to an owner of the project. For a run its address is checked again and
    its key decrypted; only this and its owner's connection check (#1043) decrypt a key.

    Raises:
        ValueError: it is gone, its owner no longer owns the project, its address is refused,
            or its key cannot be decrypted (the message names no key).
    """
    row = Row.objects.select_related("owner").filter(pk=connection_id).first()
    if row is None or role_of(row.owner, store.slug) != OWNER:
        raise ValueError(GONE)
    if not with_key:
        return as_connection(row)
    if row.base_url:
        check_address(row.base_url)
    key = secret.decrypt(row.key_token, row.name) if row.key_token else None
    return as_connection(row, key)
