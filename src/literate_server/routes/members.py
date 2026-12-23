"""The server's own members routes (H12-2b, SPEC §3.10 "Accounts"): who is on a project and in
which role, and the names of the accounts an owner may add.

Who may call them is decided by :class:`~literate_server.members.Member` alone: any member reads
the list; every write under ``/projects/{slug}/members`` is in
:data:`~literate_server.members.OWNER_ONLY`. These routes add one rule of their own: a project
always keeps at least one owner (409 otherwise).
"""

from __future__ import annotations

from typing import Any, Literal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpRequest
from ninja import NinjaAPI, Schema
from ninja.errors import HttpError

from literate.api.context import ApiContext
from literate_server.members import OWNER, add_member
from literate_server.store.models import Membership

NO_ACCOUNT = "There is no active account named {username!r}"
NOT_A_MEMBER = "{username!r} is not a member of this project"
LAST_OWNER = (
    "A project needs at least one owner: make someone else an owner before removing or"
    " changing this one"
)


class RoleIn(Schema):
    """Body of ``PUT /projects/{slug}/members/{username}``: the role to give."""

    role: Literal["owner", "reviewer", "read-only"]


def _row(member: Membership) -> dict[str, str]:
    return {"username": member.user.username, "role": member.role}


def _keeps_an_owner(slug: str, username: str) -> None:
    """409 when ``username`` is an owner and no other owner has an active account (an owner who
    cannot log in does not count). Locks the owners' rows, so two owners stepping down at once
    cannot both pass."""
    owners = list(
        Membership.objects.select_for_update(of=("self",))
        .filter(project__slug=slug, role=OWNER)
        .values_list("user__username", "user__is_active")
    )
    if username in {name for name, _ in owners} and not any(
        active for name, active in owners if name != username
    ):
        raise HttpError(409, LAST_OWNER)


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the members routes and ``GET /users`` to ``api`` (``ctx`` is not needed: memberships
    live only in the server's database)."""

    @api.get("/users")
    def users(request: HttpRequest) -> dict[str, list[str]]:
        """The usernames of the active accounts, for the members picker; names only."""
        names = get_user_model().objects.filter(is_active=True).order_by("username")
        return {"users": list(names.values_list("username", flat=True))}

    @api.get("/projects/{slug}/members")
    def list_members(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The project's members and their roles, and the caller's own role (``role``)."""
        found = Membership.objects.filter(project__slug=slug).select_related("user")
        return {
            "members": [_row(m) for m in found.order_by("user__username")],
            "role": request.role,  # type: ignore[attr-defined]
        }

    @api.put("/projects/{slug}/members/{username}")
    def put_member(request: HttpRequest, slug: str, username: str, body: RoleIn) -> dict[str, str]:
        """Add ``username`` to the project with ``role``, or change their role."""
        user = get_user_model().objects.filter(username=username, is_active=True).first()
        if user is None:
            raise HttpError(404, NO_ACCOUNT.format(username=username))
        with transaction.atomic():
            if body.role != OWNER:
                _keeps_an_owner(slug, username)
            return _row(add_member(slug, user, body.role))

    @api.delete("/projects/{slug}/members/{username}")
    def delete_member(request: HttpRequest, slug: str, username: str) -> dict[str, str]:
        """Take ``username`` off the project."""
        with transaction.atomic():
            _keeps_an_owner(slug, username)
            deleted, _ = Membership.objects.filter(
                project__slug=slug, user__username=username
            ).delete()
        if not deleted:
            raise HttpError(404, NOT_A_MEMBER.format(username=username))
        return {"removed": username}
