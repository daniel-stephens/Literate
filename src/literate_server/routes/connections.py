"""A person's own model connections (H13-6a): ``GET``/``POST /connections`` and
``PUT``/``DELETE /connections/{id}``, and ``POST /connections/{id}/check`` (#1043), for the
logged-in user only (another's is 404).

The key is encrypted before it is written (:mod:`literate_server.connections.secret`) and never
answered: a connection says only whether it has a key and the key's last four characters. The body
is parsed here, not by django-ninja, so a refusal never echoes what was sent (ninja's validation
errors carry the input, and the input holds the key). The activity record has the write but no
body (:class:`~literate_server.activity.record.RecordWrites`).
"""

from __future__ import annotations

import json
from typing import Any, Literal, TypeVar

import httpx2
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone
from ninja import NinjaAPI, Status
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.api.config import check_with_key, list_models_with_key
from literate.api.context import ApiContext
from literate.core.nul import contains_nul
from literate_server.connections import secret
from literate_server.connections.address import AddressError, check_address
from literate_server.connections.lookup import as_connection
from literate_server.connections.models import ModelConnection

NOT_FOUND = "no model connection {id}"
NEEDS_KEY = "An {kind} connection needs an API key"
NEEDS_URL = "An OpenAI-compatible connection needs its server's address"
NO_URL = "Only an OpenAI-compatible connection takes an address"
BOTH_PRICES = "Give both prices (input and output, USD per million tokens) or neither"
TAKEN = "You already have a connection named {name!r}"
KIND_MISMATCH = "A saved key is sent only to its own provider: type a key for this one"

_T = TypeVar("_T", bound=BaseModel)

CHECK_TRANSPORT: httpx2.BaseTransport | None = None
"""The transport the connection check calls the provider with; tests set a mock one."""


class ConnectionIn(BaseModel):
    """What a person sends. ``api_key``: ``None`` keeps the saved key (on update), ``""`` removes
    it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    kind: Literal["openai", "openai-compatible", "anthropic"]
    model: str = Field(min_length=1, max_length=100)
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=500)
    price_in: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    price_out: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ModelsIn(BaseModel):
    """What the form sends to list models (#1054): the provider, its address, and a typed key or
    the id of one of the person's own connections whose saved key is used."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["openai", "openai-compatible", "anthropic"]
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=500)
    connection_id: int | None = None


def _parse(request: HttpRequest) -> ConnectionIn:
    """The body, or 422 naming the fields at fault and never their values."""
    return _body(request, ConnectionIn)


def _body(request: HttpRequest, shape: type[_T]) -> _T:
    try:
        data = json.loads(request.body or b"{}")
        if contains_nul(data):
            raise HttpError(422, "The request contains a NUL character, which cannot be stored")
        return shape.model_validate(data)
    except (ValueError, UnicodeDecodeError) as exc:  # ValidationError is a ValueError
        if isinstance(exc, ValidationError):
            fields = sorted({".".join(map(str, e["loc"])) or "body" for e in exc.errors()})
            raise HttpError(422, f"Check these fields: {', '.join(fields)}") from None
        raise HttpError(422, "The body is not JSON") from None


def as_json(row: ModelConnection) -> dict[str, Any]:
    """What a route answers about ``row``: never the key."""
    found = as_connection(row)
    return {
        "id": row.pk,
        "name": row.name,
        "kind": row.kind,
        "model": row.model,
        "base_url": row.base_url or None,
        "host": found.host,
        "has_key": bool(row.key_token),
        "key_last4": row.key_last4 or None,
        "price_in": row.price_in,
        "price_out": row.price_out,
        "free": found.free,
    }


def _apply(row: ModelConnection, body: ConnectionIn) -> None:
    """Check ``body`` and write it onto ``row`` (not saved); the key is encrypted here."""
    if (body.price_in is None) != (body.price_out is None):
        raise HttpError(422, BOTH_PRICES)
    base_url = body.base_url or ""
    if body.kind == "openai-compatible":
        if not base_url:
            raise HttpError(422, NEEDS_URL)
        try:
            check_address(base_url)
        except AddressError as exc:
            raise HttpError(422, str(exc)) from None
    elif base_url:
        raise HttpError(422, NO_URL)
    if body.api_key:
        try:
            row.key_token = secret.encrypt(body.api_key)
        except secret.KeySecretError as exc:
            raise HttpError(422, str(exc)) from None
        # a short token (a local gateway's) would be shown whole: show the end only of a long key
        row.key_last4 = body.api_key[-4:] if len(body.api_key) >= 12 else ""
    elif body.api_key == "":
        row.key_token, row.key_last4 = "", ""
    if body.kind != "openai-compatible" and not row.key_token:
        raise HttpError(
            422, NEEDS_KEY.format(kind="OpenAI" if body.kind == "openai" else "Anthropic")
        )
    row.name, row.kind, row.model, row.base_url = (
        body.name,
        body.kind,
        body.model,
        base_url.rstrip("/"),
    )
    row.price_in, row.price_out = body.price_in, body.price_out
    row.updated = timezone.now()


def _save(row: ModelConnection) -> None:
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError:
        raise HttpError(422, TAKEN.format(name=row.name)) from None


def _mine(request: HttpRequest, connection_id: int) -> ModelConnection:
    row = ModelConnection.objects.filter(pk=connection_id, owner=request.user).first()
    if row is None:
        raise HttpError(404, NOT_FOUND.format(id=connection_id))
    return row


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the connection routes (any logged-in person, their own connections only)."""

    @api.get("/connections", response={200: list[dict[str, Any]]})
    def list_connections(request: HttpRequest) -> list[dict[str, Any]]:
        """The logged-in user's connections, by name."""
        rows = ModelConnection.objects.filter(owner=request.user).order_by("name", "pk")
        return [as_json(row) for row in rows]

    @api.post("/connections", response={201: dict[str, Any]})
    def create_connection(request: HttpRequest) -> Status[dict[str, Any]]:
        """Save a new connection; 201 with it (without the key)."""
        row = ModelConnection(owner=request.user)
        _apply(row, _parse(request))
        _save(row)
        return Status(201, as_json(row))

    @api.post("/connections/models", response={200: dict[str, Any]})
    def list_models(request: HttpRequest) -> dict[str, Any]:
        """The models a key can use, for the form's dropdown (#1054): a typed key, or the saved
        key of one of the person's own connections. No tokens are spent and no key is answered;
        an address is checked as saving checks it."""
        body = _body(request, ModelsIn)
        base_url = (body.base_url or "").rstrip("/") or None
        if body.kind == "openai-compatible" and not base_url:
            raise HttpError(422, NEEDS_URL)
        if body.kind != "openai-compatible":
            base_url = None
        key = body.api_key or None
        try:
            if base_url:
                check_address(base_url)
            if key is None and body.connection_id is not None:
                row = _mine(request, body.connection_id)
                if row.kind != body.kind:  # a saved key goes only to its own provider (R1-6)
                    raise HttpError(422, KIND_MISMATCH)
                key = secret.decrypt(row.key_token, row.name) if row.key_token else None
        except (AddressError, secret.KeySecretError) as exc:
            raise HttpError(422, str(exc)) from None
        if key is None and body.kind != "openai-compatible":
            raise HttpError(
                422, NEEDS_KEY.format(kind="OpenAI" if body.kind == "openai" else "Anthropic")
            )
        return list_models_with_key(body.kind, base_url, key, CHECK_TRANSPORT)

    # registered before /connections/{connection_id}, which would take "models" as an id

    @api.put("/connections/{connection_id}", response={200: dict[str, Any]})
    def update_connection(request: HttpRequest, connection_id: int) -> dict[str, Any]:
        """Replace a connection's fields; its key only when a new one (or ``""``) is sent."""
        row = _mine(request, connection_id)
        _apply(row, _parse(request))
        _save(row)
        return as_json(row)

    @api.delete("/connections/{connection_id}", response={204: None})
    def delete_connection(request: HttpRequest, connection_id: int) -> Status[None]:
        """Delete a connection; a review naming it can no longer run until another is chosen."""
        _mine(request, connection_id).delete()
        return Status(204, None)

    @api.post("/connections/{connection_id}/check", response={200: dict[str, Any]})
    def check_connection(request: HttpRequest, connection_id: int) -> dict[str, Any]:
        """Ask the provider for its models with the connection's own key: does it answer, is the
        model there (#1043). No tokens are spent and the key is never answered. Its address is
        checked again first, as a run's is."""
        row = _mine(request, connection_id)
        try:
            if row.base_url:
                check_address(row.base_url)
            key = secret.decrypt(row.key_token, row.name) if row.key_token else None
        except (AddressError, secret.KeySecretError) as exc:
            raise HttpError(422, str(exc)) from None
        return check_with_key(row.kind, row.model, row.base_url or None, key, CHECK_TRANSPORT)
