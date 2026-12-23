"""Who did it (H12-3, SPEC §3.10 "Accounts"): on the server, the ``by`` of every write is the
logged-in user, never a value the browser sends.

The routes declare ``by`` as the CLI and the ``literate.api`` functions do: a query parameter
(``?by=``) or a field of the JSON body. :func:`record_the_session_user` wraps, in one place, every
operation of the API that takes one: before the handler runs, the ``by`` it was sent is replaced
with the session's username (:func:`actor`). A different name sent by the client is ignored, not
refused: the session is the only source of who did it, so a stale page or a script that names
someone else still records the person who is logged in (``decisions/562.md``). The CLI and the
folder store keep the typed ``--by``; :mod:`literate` does not know about sessions.

A username that is not a person's id (:func:`literate.core.decisions.is_person`) cannot act. The
reserved names (``agent``, ``system``, ``""``, and ``auto`` unless the eval flag allows it) are
refused by the core's own checks on every route (``require_human``: 409 or 422), as a typed one was.
The core does not refuse the others (``…-agent``, ``literate-cli``) on every route, so they are
refused here with 403 before the handler runs. ``createsuperuser`` can still create such an
account; ``adduser`` refuses them all.
"""

from __future__ import annotations

import functools
import inspect
import types
from collections.abc import Callable
from typing import Annotated, Any, Union, get_args, get_origin

from django.http import HttpRequest
from ninja import NinjaAPI
from ninja.errors import HttpError
from ninja.operation import Operation
from pydantic import BaseModel

from literate.core.decisions import is_person
from literate.core.machine import RESERVED_APPROVERS

BY = "by"
"""The name of the parameter, or body field, that says who did it."""

NOT_A_PERSON = (
    "This account's name is kept for the agents, so it cannot act: ask an admin for an account "
    "with a person's name."
)
"""Why a write from an account named like an agent is refused (403)."""

WRAPPED = "_literate_by_from_session"
"""Set on a handler :func:`record_the_session_user` wrapped (what the route-table test checks)."""


def actor(request: HttpRequest) -> str:
    """The logged-in user's username: who a write is recorded as."""
    return str(request.user.get_username())


def _models(annotation: Any) -> list[type[BaseModel]]:
    """The pydantic models in ``annotation``: itself, or inside ``X | None`` or ``Annotated``."""
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        return [annotation]
    if get_origin(annotation) in (Union, types.UnionType, Annotated):
        args = get_args(annotation)
        inner = args[:1] if get_origin(annotation) is Annotated else args
        return [model for arg in inner for model in _models(arg)]
    return []


def by_parameters(operation: Operation) -> tuple[bool, tuple[str, ...]]:
    """Whether ``operation`` takes ``by`` as a query parameter, and the names of its body
    parameters whose model has a ``by`` field."""
    query = False
    bodies: list[str] = []
    for name, parameter in operation.signature.signature.parameters.items():
        annotation = parameter.annotation
        if name == BY:
            query = True
        elif any(BY in model.model_fields for model in _models(annotation)):
            bodies.append(name)
    return query, tuple(bodies)


def _wrap(view: Callable[..., Any], query: bool, bodies: tuple[str, ...]) -> Callable[..., Any]:
    @functools.wraps(view)
    def handler(request: HttpRequest, **values: Any) -> Any:
        who = actor(request)
        if not is_person(who) and who not in RESERVED_APPROVERS:
            raise HttpError(403, NOT_A_PERSON)
        if query:
            values[BY] = who
        for name in bodies:
            body = values.get(name)
            if isinstance(body, BaseModel):
                values[name] = body.model_copy(update={BY: who})
        return view(request, **values)

    setattr(handler, WRAPPED, True)
    return handler


def operations(api: NinjaAPI) -> list[Operation]:
    """Every operation of ``api``."""
    return [
        operation
        for _prefix, router in api._routers
        for view in router.path_operations.values()
        for operation in view.operations
    ]


def record_the_session_user(api: NinjaAPI) -> None:
    """Make every operation of ``api`` that takes ``by`` record the session's user as ``by``.

    Called once every route is registered (:func:`literate_server.api.create_api`). An operation
    with ``by`` must be synchronous (none is async; one that was would fail here, not silently
    keep the client's name).
    """
    for operation in operations(api):
        query, bodies = by_parameters(operation)
        if not (query or bodies) or getattr(operation.view_func, WRAPPED, False):
            continue
        if inspect.iscoroutinefunction(operation.view_func):
            raise TypeError(f"{operation.view_func.__name__}: an async route cannot take `by`")
        operation.view_func = _wrap(operation.view_func, query, bodies)
