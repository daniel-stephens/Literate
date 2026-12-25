"""The review's registration, funding and competing interests, kept in ``project.yaml`` (H8-13).

PRISMA 2020 asks for the registration (item 24a), the sources of support (item 25) and the
authors' competing interests (item 26) (Page MJ et al., BMJ 2021;372:n71). They are facts about
the review, not about any one stage, so a person may record or change them at any checkpoint.
Each change is logged as a ``reporting.updated`` event naming the fields that changed.
"""

from __future__ import annotations

from typing import Any

from literate.core.machine import ApprovalError, require_human
from literate.core.models import Event, ProjectMeta, Registration
from literate.core.store_api import Store

REPORTING_UPDATED = "reporting.updated"
"""The event a change to the reporting details leaves (the changed field names, no values)."""

FIELDS = ("registration", "not_registered", "funding", "competing_interests")


class ReportingError(ValueError):
    """The reporting details cannot be recorded as given; nothing was written."""


def reporting_details(meta: ProjectMeta) -> dict[str, Any]:
    """The details as JSON values (``None`` where not recorded)."""
    return {
        "registration": None
        if meta.registration is None
        else meta.registration.model_dump(mode="json"),
        "not_registered": meta.not_registered,
        "funding": meta.funding,
        "competing_interests": meta.competing_interests,
    }


def _text(value: str | None) -> str | None:
    """``None`` for an empty or blank answer: the detail is cleared, never stored as ``""``."""
    return None if value is None else (value.strip() or None)


def record_reporting(
    store: Store,
    *,
    registration: Registration | None,
    funding: str | None,
    competing_interests: str | None,
    by: str,
    not_registered: bool = False,
) -> ProjectMeta:
    """Replace the details with these values; ``None`` or blank text clears one.

    ``not_registered`` records the person's statement that the review is not registered.

    Raises:
        ReportingError: ``by`` is not a person's id, or a registration is given for a review
            stated as not registered.
    """
    try:
        require_human(by, "recording the reporting details")
    except ApprovalError as exc:
        raise ReportingError(str(exc)) from exc
    if registration is not None and not_registered:
        raise ReportingError("a review with a registration cannot be recorded as not registered")
    new: dict[str, Any] = {
        "registration": registration,
        "not_registered": not_registered,
        "funding": _text(funding),
        "competing_interests": _text(competing_interests),
    }
    old = store.meta
    changed = [f for f in FIELDS if getattr(old, f) != new[f]]
    if not changed:
        return old
    meta = store.update_meta(**new)
    store.append("events", Event(kind=REPORTING_UPDATED, by=by, data={"changed": changed}))
    return meta
