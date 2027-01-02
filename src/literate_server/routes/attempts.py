"""Attempts (H13-4a, SPEC §7): branch a project into a separate attempt, and list a project's
family of attempts. The server's own routes, not a port group: an attempt and the project it came
from are rows of the server's ``projects`` table (``attempt_of``, ``branch_point``).

Who may call them is decided by :class:`~literate_server.members.Member`: any member lists the
family; making an attempt is a write, so a read-only member gets 403 and a non-member 404. Making
an attempt calls no model and moves no stage: the attempt starts where its original stands.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from django.db import transaction
from django.http import HttpRequest
from ninja import NinjaAPI, Status
from pydantic import BaseModel, Field, field_validator

from literate.api.context import ApiContext
from literate.core.review_config import load_config, save_config
from literate.core.store import ATTEMPT_STARTED, ProjectNotFoundError
from literate_server import members
from literate_server.connections.models import ModelConnection as ConnectionRow
from literate_server.store.models import EventLog, Membership, Project
from literate_server.store.postgres import family_root


class NewAttempt(BaseModel):
    """Body of ``POST /projects/{slug}/attempts``: who makes it, its name and why."""

    by: str
    name: str = Field(min_length=1, max_length=200, pattern=r"\S")

    @field_validator("name")
    @classmethod
    def _stripped(cls, value: str) -> str:
        return value.strip()

    note: str = Field(default="", max_length=4000)


def attempt_of(project: Project) -> dict[str, Any] | None:
    """``{"slug", "point"}`` of the project ``project`` is an attempt of, or ``None``."""
    if project.attempt_of_id is None:
        return None
    parent = Project.objects.values_list("slug", flat=True).get(pk=project.attempt_of_id)
    return {"slug": parent, "point": project.branch_point}


def parents(slugs: list[str]) -> dict[str, str]:
    """The slug each attempt among ``slugs`` was branched from (projects that are not attempts are
    left out), for the project list to show attempts under their original (H13-4b)."""
    return dict(
        Project.objects.filter(slug__in=slugs, attempt_of__isnull=False).values_list(
            "slug", "attempt_of__slug"
        )
    )


def makers(projects: list[Project]) -> dict[int, str | None]:
    """Who made each attempt among ``projects``, by project id, in one query (#631): the ``by``
    of the attempt's own first event, the one after the events copied from its original. An
    attempt branched from another attempt also holds that one's copied ``attempt.started`` event,
    so only the event at ``branch_point + 1`` counts."""
    points = {p.pk: p.branch_point + 1 for p in projects if p.branch_point is not None}
    found: dict[int, str | None] = {}
    rows = EventLog.objects.filter(project_id__in=points, kind=ATTEMPT_STARTED).values_list(
        "project_id", "seq", "record"
    )
    for project_id, seq, record in rows:
        if seq == points[project_id]:
            found[project_id] = record.get("by") if isinstance(record, dict) else None
    return found


def entry(project: Project, parent: str | None, made_by: str | None) -> dict[str, Any]:
    """One project of a family: its slug and name, who made it (``made_by``, from
    :func:`makers`) and when, its ``parent`` and branch point (``None`` for the first project),
    and where it stands (the stored meta's checkpoint and status, as the last stage event left
    them)."""
    meta = project.meta
    return {
        "slug": project.slug,
        "name": meta.get("name"),
        "made_by": made_by,
        "made_at": project.created.isoformat(),
        "parent": parent,
        "point": project.branch_point,
        "checkpoint": meta.get("current_stage"),
        "status": meta.get("stage_status"),
    }


def family(slug: str) -> list[Project]:
    """The family of project ``slug``: its first project, then every attempt made from it or from
    one of its attempts, each after its parent (breadth first, oldest first)."""
    project = Project.objects.filter(slug=slug).first()
    if project is None:  # a superuser may ask of any slug
        raise ProjectNotFoundError(f"no project {slug!r}")
    found = [family_root(project)]
    queue = deque(found)
    while queue:
        children = list(
            Project.objects.filter(attempt_of=queue.popleft()).order_by("created", "pk")
        )
        found += children
        queue.extend(children)
    return found


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the attempts routes to ``api``, over ``ctx``."""

    @api.post("/projects/{slug}/attempts", response={201: dict[str, Any]})
    def make_attempt(request: HttpRequest, slug: str, body: NewAttempt) -> Status[dict[str, Any]]:
        """Branch project ``slug`` into a new attempt (``Store.branch``); the caller owns it and
        the original's members keep their roles in it. The original is not changed."""
        with ctx.writing(slug), transaction.atomic():
            attempt = ctx.store(slug).branch(body.name, body.by, body.note.strip())
            project = Project.objects.get(slug=attempt.slug)
            Membership.objects.bulk_create(
                Membership(project=project, user_id=user, role=role)
                for user, role in Membership.objects.filter(project__slug=slug).values_list(
                    "user_id", "role"
                )
            )
            members.add_member(attempt.slug, request.user, members.OWNER)
            # An attempt runs on a model connection only if its maker owns it: otherwise each
            # attempt would spend the review's remaining budget again on someone else's key.
            # The same holds for each task's own connection (#1057).
            config = load_config(attempt)
            named = {config.connection, *config.tasks.values()} - {None}
            mine = set(
                ConnectionRow.objects.filter(pk__in=named, owner=request.user).values_list(
                    "pk", flat=True
                )
            )
            if named - mine:
                save_config(
                    attempt,
                    {
                        **config.model_dump(),
                        "connection": config.connection if config.connection in mine else None,
                        "tasks": {t: c for t, c in config.tasks.items() if c in mine},
                    },
                    body.by,
                )
        return Status(201, entry(project, slug, makers([project]).get(project.pk)))

    @api.get("/projects/{slug}/attempts")
    def list_attempts(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The family of project ``slug``: its first project (``root``) and every attempt in it,
        nested ones included, each with its parent and branch point. A project of the family the
        caller is not a member of is left out."""
        projects = family(slug)
        slug_of = {p.pk: p.slug for p in projects}
        shown = set(members.visible(request.user, [p.slug for p in projects]))
        root = projects[0].slug
        listed = [p for p in projects if p.slug in shown]
        made_by = makers(listed)
        return {
            "root": root if root in shown else None,
            "projects": [
                entry(p, slug_of.get(p.attempt_of_id or 0), made_by.get(p.pk)) for p in listed
            ],
        }
