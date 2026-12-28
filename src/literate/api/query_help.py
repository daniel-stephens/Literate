"""Query help in Gather (#958, SPEC §3.8): the query agent drafts one query per database for the
person to run there themselves. No database is called here, with searching on or off.

The contract, in the routes of ``docs/port/routes.md``:

``GET /projects/{slug}/query-help`` (read, at any time)
    :class:`QueryHelpView`: the databases on offer and the latest plan, or ``null``.
``POST /projects/{slug}/query-help/run`` (write, 202 with the job)
    :class:`DraftQueries`: draft a plan for the picked databases, or revise the latest one. A
    revision starts from the saved plan's concepts and keywords and keeps every query a person
    wrote (#595's rules, :func:`~literate.core.queryplan.keep_own_queries`).
``PUT /projects/{slug}/query-help`` (write, 200)
    :class:`QueryHelpEdit`: the person's edits, saved as the next version at once (no job, no
    LLM). A 409 when ``base_version`` is not the latest version.

Writes are taken at ``gather.upload`` only, as imports are, and are refused (409) while a job of
the project is queued or running. A query-help plan is its own versioned file
(``searches/help.vNNN.yaml``), never ``gather.search``'s plan.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from literate.api.gather import PlanEdit
from literate.core.databases import DatabaseInfo

NOT_RUN_HERE = (
    "No query is run here: run each one in its database yourself, export the results and add "
    "the file with Import a database export."
)
"""Said with every plan: query help writes queries; it never checks them in a database."""


class DraftQueries(BaseModel):
    """Body of ``POST …/query-help/run``: the databases to draft for and the person's
    instructions (a revision's "what to change")."""

    model_config = ConfigDict(extra="forbid")

    databases: list[str] = Field(min_length=1)
    """Ids of :data:`~literate.core.databases.DATABASES`, stored in the plan as its picks."""
    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None


class QueryHelpEdit(PlanEdit):
    """Body of ``PUT …/query-help``: the plan edit of ``gather.search`` (queries changed, added
    or removed, and the whole list of concepts when given) plus the version it was made on."""

    base_version: int = Field(ge=1)


class PlanVersion(BaseModel):
    """The latest plan as :class:`QueryHelpView` gives it: the
    :class:`~literate.core.queryplan.QueryPlan` fields (each query's ``check`` is ``null``),
    with its version."""

    version: int = Field(ge=1)
    plan: dict[str, Any]
    """A :class:`~literate.core.queryplan.QueryPlan` as JSON: ``concepts``, ``queries``,
    ``perspectives``, ``notes``, ``databases`` (the picks) and ``by`` (who wrote the version)."""


class QueryHelpView(BaseModel):
    """Body of ``GET …/query-help``."""

    databases: list[DatabaseInfo]
    """Every database on offer, in order; labels and notes live only here."""
    plan: PlanVersion | None
    """The latest plan, or ``None`` before the first draft."""
    not_run_here: str = NOT_RUN_HERE
    can_write: bool
    """Whether drafting and saving are taken now (the project is at ``gather.upload``)."""
