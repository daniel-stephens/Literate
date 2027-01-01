"""Tests of the databases query help offers (#958)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from literate.api.query_help import DraftQueries, QueryHelpEdit, QueryHelpView
from literate.core.databases import DATABASES, database_label
from literate.core.queryplan import QUERY_AGENT_OUTPUT_SCHEMA, Concept, PlannedQuery, QueryPlan

ASKED = (
    "scopus", "web_of_science", "acm", "ieee", "pubmed",
    "google_scholar", "arxiv", "openalex", "semantic_scholar", "crossref",
)  # fmt: skip


CONNECTORS = (
    "arxiv",
    "pubmed",
    "openalex",
    "semantic_scholar",
    "crossref",
    "ieee",
    "acm",
    "scopus",
)
"""The databases the connectors searched (taken out in #974): plans stored with them still load."""


def test_the_list_holds_every_database_asked_for_and_every_old_connector() -> None:
    assert set(ASKED) <= DATABASES.keys()
    assert set(CONNECTORS) <= DATABASES.keys()
    labels = [info.label for info in DATABASES.values()]
    assert len(set(labels)) == len(labels)
    for info in DATABASES.values():
        assert info.syntax.strip() and info.export.strip() and all(f.strip() for f in info.fields)
    assert database_label("web_of_science") == "Web of Science"
    assert database_label("nowhere") == "nowhere"


def test_google_scholars_notes_say_how_to_add_its_papers() -> None:
    scholar = DATABASES["google_scholar"]
    assert "256 characters" in scholar.syntax
    assert "No bulk export" in scholar.export
    assert "PDF" in scholar.export and "RIS" in scholar.export


def test_a_plan_may_hold_a_database_without_a_connector() -> None:
    plan = QueryPlan(
        protocol_version=1,
        concepts=(Concept(name="sleep", terms=("sleep", "insomnia")),),
        queries=(
            PlannedQuery(database="web_of_science", query="TS=(sleep OR insomnia)"),
            PlannedQuery(database="google_scholar", query='"sleep loss" memory'),
        ),
        databases=("web_of_science", "google_scholar"),
        by="query-agent",
    )
    assert plan.databases == ("web_of_science", "google_scholar")
    with pytest.raises(ValidationError):
        PlannedQuery(database="nowhere", query="x")
    with pytest.raises(ValidationError):
        plan.model_validate({**plan.model_dump(), "databases": ["scopus", "scopus"]})


def test_the_agent_schema_takes_every_database() -> None:
    """#974: no connector list is left; query help narrows the enum to the picked databases."""
    schema = QUERY_AGENT_OUTPUT_SCHEMA["properties"]["queries"]
    assert schema["items"]["properties"]["database"]["enum"] == list(DATABASES)
    assert schema["maxItems"] == len(DATABASES)


def test_the_route_bodies() -> None:
    assert DraftQueries(databases=["scopus"]).request == ""
    with pytest.raises(ValidationError):
        DraftQueries(databases=[])
    with pytest.raises(ValidationError, match="unknown database nowhere"):
        DraftQueries(databases=["scopus", "nowhere"])
    with pytest.raises(ValidationError, match="picked twice"):
        DraftQueries(databases=["scopus", "scopus"])
    edit = QueryHelpEdit(by="ana", base_version=2, queries=[{"database": "scopus", "query": "x"}])
    assert edit.base_version == 2 and edit.remove == []
    view = QueryHelpView(databases=list(DATABASES.values()), plan=None, can_write=True)
    said = view.model_dump(mode="json")["not_run_here"]
    assert said.startswith("No query is run here") and "record how many records" in said
