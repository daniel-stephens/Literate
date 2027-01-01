"""The query plan: concept blocks and the queries of each database (SPEC §3.8), and the
perspectives the queries leave out (H13-1). The agent drafts one query per database; a person may
add more (H13-1b), up to :data:`MAX_QUERIES_PER_DATABASE` on one database.

Query help (#958) drafts it, and the store keeps every version. The agent submits concepts and
queries only (:data:`QUERY_AGENT_OUTPUT_SCHEMA`). Plans stored by ``gather.search`` (taken out in
#973) as ``searches/plan.vNNN.yaml`` also hold checks — each query's pilot run, the database's
total and which seed papers it found, with the plan's seeds and recall — filled in by code; they
are still read as written. Matching seeds to search results went with the connectors (#974).
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Annotated, Any, Final, Literal

import jsonschema
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from literate.core.databases import DATABASES

MAX_CONCEPTS = 8
MAX_TERMS = 30
MAX_TERM = 200
MAX_PERSPECTIVES = 8
MAX_QUERIES_PER_DATABASE = 5
"""Most queries a plan holds on one database: the agent's and the person's own."""
MAX_QUERY = 1000
QUERY_HELP_KIND: Final = "query_help"
"""The store's document kind of a query-help plan (#958)."""
MAX_RETRIEVED = 100_000_000
"""Most records a person may record for one query."""
MAX_TEXT = 1000
_NOT_BLANK = r"\S"
_ERROR_CHARS = 300

Term = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TERM, pattern=_NOT_BLANK)]
QueryText = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_QUERY, pattern=_NOT_BLANK)
]
Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT, pattern=_NOT_BLANK)]


class QueryPlanError(ValueError):
    """A plan file or agent output that cannot be read as a query plan."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Concept(_Frozen):
    """One concept block: a name and the synonyms a query ORs together."""

    name: Term
    terms: tuple[Term, ...] = Field(min_length=1, max_length=MAX_TERMS)


PerspectiveKind = Literal["field", "synonyms", "opposing", "other"]
PERSPECTIVE_KINDS: dict[str, str] = {
    "field": "Another field's terms",
    "synonyms": "Other words for the same thing",
    "opposing": "An opposing view",
    "other": "Something else",
}
"""Each kind of perspective and how it is named to a person (the report and the web UI)."""


class Perspective(_Frozen):
    """A view of the topic the plan's queries do not cover (H13-1): what it is, why papers written
    from it could matter to the review, and terms that would find them. The agent names it; the
    person decides whether the search should cover it."""

    kind: PerspectiveKind
    name: Term
    why: Text
    terms: tuple[Term, ...] = Field(default=(), max_length=MAX_TERMS)


class PilotCheck(_Frozen):
    """What running a planned query once showed (filled in by code); only in plans stored by
    ``gather.search`` before #973, read as written."""

    run_id: str
    status: Literal["ok", "skipped", "failed"]
    reason: str | None = None
    total: int | None = Field(default=None, ge=0)
    returned: int = Field(default=0, ge=0)
    found_seeds: tuple[str, ...] = ()
    missed_seeds: tuple[str, ...] = ()


class PlannedQuery(_Frozen):
    """One database's query in its own syntax, why it looks that way, and its check."""

    database: str
    query: QueryText
    rationale: Text | None = None
    check: PilotCheck | None = None
    by: str | None = None
    """The person who added or last edited this query; ``None`` for one the agent drafted. A
    person's own query is kept as it is when the agent drafts the plan again (#595)."""
    retrieved: int | None = Field(default=None, ge=0, le=MAX_RETRIEVED)
    """How many records the database returned when the person ran the query on its site, as
    they recorded it (#1047); ``None`` until they do. A query with a result is kept as it is
    when the agent drafts again: it is a search that was run."""
    searched_on: date | None = None
    """When the person ran it, as they recorded it (#1047)."""
    recorded_by: str | None = None
    """Who recorded ``retrieved`` and ``searched_on`` (#1047)."""

    @model_validator(mode="after")
    def _known_database(self) -> PlannedQuery:
        """Any database of :data:`~literate.core.databases.DATABASES`: query help (#958) drafts
        for databases with no connector too. Plans stored by ``gather.search`` (taken out in
        #973) hold only the connectors' databases."""
        if self.database not in DATABASES:
            raise ValueError(
                f"unknown database {self.database!r}; expected one of {', '.join(DATABASES)}"
            )
        return self


class QueryPlan(_Frozen):
    """A whole plan version: what ``plan.vNNN.yaml`` holds."""

    protocol_version: int = Field(ge=1)
    concepts: tuple[Concept, ...] = Field(min_length=1, max_length=MAX_CONCEPTS)
    queries: tuple[PlannedQuery, ...] = Field(
        min_length=1, max_length=len(DATABASES) * MAX_QUERIES_PER_DATABASE
    )
    notes: Text | None = None
    perspectives: tuple[Perspective, ...] = Field(default=(), max_length=MAX_PERSPECTIVES)
    """What the queries leave out, as the agent sees it; empty in plans from before H13-1."""
    seeds: tuple[str, ...] = ()
    """Library paper ids the queries should find."""
    recall: float | None = Field(default=None, ge=0.0, le=1.0)
    """Share of seeds found by at least one query; ``None`` without seeds or checks."""
    missed_seeds: tuple[str, ...] = ()
    """Seeds no query found."""
    databases: tuple[str, ...] = ()
    """Query help (#958): the databases the person picked, the ones the agent drafts for; empty
    in a ``gather.search`` plan."""
    by: str | None = None
    """Query help (#958): who wrote this version, the agent's id or the person's; ``None`` in a
    ``gather.search`` plan."""

    @model_validator(mode="after")
    def _distinct_queries(self) -> QueryPlan:
        """Two queries on a database differ (a run is matched to its query by database and
        text), and no database has more than :data:`MAX_QUERIES_PER_DATABASE`."""
        keys = [query_key(q.database, q.query) for q in self.queries]
        repeated = sorted({k[0] for k in keys if keys.count(k) > 1})
        if repeated:
            raise ValueError(f"the same query twice on {', '.join(repeated)}")
        databases = [q.database for q in self.queries]
        crowded = sorted({d for d in databases if databases.count(d) > MAX_QUERIES_PER_DATABASE})
        if crowded:
            raise ValueError(
                f"at most {MAX_QUERIES_PER_DATABASE} queries on a database; more on "
                f"{', '.join(crowded)}"
            )
        unknown = sorted(set(self.databases) - DATABASES.keys())
        if unknown or len(set(self.databases)) != len(self.databases):
            raise ValueError(f"databases must be distinct ids of {', '.join(DATABASES)}")
        return self


def query_key(database: str, query: str) -> tuple[str, str]:
    """What identifies a query within a plan, and the run of it: its database and its text with
    whitespace collapsed (so re-typing a query with another line break is the same query)."""
    return database, " ".join(query.split())


# ---- file form -----------------------------------------------------------------------------------


def plan_to_yaml(plan: QueryPlan) -> str:
    """``plan`` as YAML, keys in model order; :func:`plan_from_yaml` reverses it."""
    return yaml.safe_dump(
        plan.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100
    )


def plan_from_yaml(text: str) -> QueryPlan:
    """Parse a plan file.

    Raises:
        QueryPlanError: not YAML, or the content breaks the model.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise QueryPlanError(f"query plan is not valid YAML: {_short(exc)}") from exc
    try:
        return QueryPlan.model_validate(data)
    except ValidationError as exc:
        raise QueryPlanError(f"invalid query plan: {_short(exc)}") from exc


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"


# ---- the query agent's output --------------------------------------------------------------------


def _string(max_length: int) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": max_length, "pattern": _NOT_BLANK}


QUERY_AGENT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "concepts": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_CONCEPTS,
            "items": {
                "type": "object",
                "properties": {
                    "name": _string(MAX_TERM),
                    "terms": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_TERMS,
                        "items": _string(MAX_TERM),
                    },
                },
                "required": ["name", "terms"],
                "additionalProperties": False,
            },
        },
        "queries": {
            "type": "array",
            "minItems": 1,
            "maxItems": len(DATABASES),
            "items": {
                "type": "object",
                "properties": {
                    "database": {"type": "string", "enum": list(DATABASES)},
                    "query": _string(MAX_QUERY),
                    "rationale": _string(MAX_TEXT),
                },
                "required": ["database", "query", "rationale"],
                "additionalProperties": False,
            },
        },
        "notes": _string(MAX_TEXT),
        "perspectives": {
            "type": "array",
            "maxItems": MAX_PERSPECTIVES,
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(PERSPECTIVE_KINDS)},
                    "name": _string(MAX_TERM),
                    "why": _string(MAX_TEXT),
                    "terms": {"type": "array", "maxItems": MAX_TERMS, "items": _string(MAX_TERM)},
                },
                "required": ["kind", "name", "why"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["concepts", "queries"],
    "additionalProperties": False,
}
"""What the query agent submits, on any database of :data:`~literate.core.databases.DATABASES`;
query help narrows the enum to the databases the person picked
(:func:`literate.stages.query_help.output_schema`). One query per database: the run's output rules
send a repeated database back for correction (query help's output rules, #960), and
:func:`plan_from_output` is the final check. Only a person adds a second query on a database."""


def own_queries(plan: QueryPlan) -> list[PlannedQuery]:
    """The queries of ``plan`` a person added or edited or ran: those with ``by`` or a recorded
    result (#1047), and, in a plan stored before ``by`` (#595), those whose rationale says so."""
    return [
        q
        for q in plan.queries
        if q.by is not None
        or q.retrieved is not None
        or (q.rationale or "").startswith(("Added by ", "Edited by "))
    ]


def keep_own_queries(draft: QueryPlan, previous: QueryPlan | None) -> QueryPlan:
    """``draft`` (the agent's new plan) with the person's own queries of ``previous`` kept as
    they are (#595). On each database the agent's queries come first, then the person's, with
    these rules:

    * a query of the draft that is one of the person's (:func:`query_key`) is replaced by the
      person's entry, so it stays marked as theirs and is carried over the next time too;
    * the person's queries win the room: when theirs and the agent's together pass
      :data:`MAX_QUERIES_PER_DATABASE`, the agent's are left out, last first;
    * their checks are dropped: the plan is checked afresh.

    A database only the person searched keeps its place after the draft's databases."""
    if previous is None:
        return draft
    mine: dict[str, list[PlannedQuery]] = {}
    for query in own_queries(previous):
        mine.setdefault(query.database, []).append(query.model_copy(update={"check": None}))
    if not mine:
        return draft
    order = list(dict.fromkeys([q.database for q in draft.queries] + list(mine)))
    queries: list[PlannedQuery] = []
    for database in order:
        own = mine.get(database, [])
        theirs = {query_key(q.database, q.query) for q in own}
        agents = [
            q
            for q in draft.queries
            if q.database == database and query_key(q.database, q.query) not in theirs
        ]
        room = max(0, MAX_QUERIES_PER_DATABASE - len(own))
        queries += [*agents[:room], *own]
    return draft.model_copy(update={"queries": tuple(queries)})


def plan_from_output(output: Any, protocol_version: int) -> QueryPlan:
    """The agent's output as an unchecked plan for ``protocol_version``.

    Raises:
        QueryPlanError: the output breaks :data:`QUERY_AGENT_OUTPUT_SCHEMA` or the model.
    """
    try:
        jsonschema.validate(output, QUERY_AGENT_OUTPUT_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise QueryPlanError(f"invalid query agent output: {_short(exc)}") from exc
    databases = [q["database"] for q in output["queries"]]
    repeated = sorted({d for d in databases if databases.count(d) > 1})
    if repeated:
        raise QueryPlanError(
            f"invalid query agent output: one query per database; repeated: {', '.join(repeated)}"
        )
    try:
        return QueryPlan.model_validate({**output, "protocol_version": protocol_version})
    except ValidationError as exc:
        raise QueryPlanError(f"invalid query agent output: {_short(exc)}") from exc


# ---- titles --------------------------------------------------------------------------------------


def normalise_title(title: str) -> str:
    """Lower case, accents and punctuation dropped, single spaces: titles compare equal."""
    text = unicodedata.normalize("NFKD", title)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^\w\s]|_", " ", text).split())
