"""The query plan document, the agent's output schema and seed matching (issue H2-4b)."""

from __future__ import annotations

from typing import Any

import pytest

from literate.core.models import PaperRecord
from literate.core.queryplan import (
    MAX_CONCEPTS,
    MAX_PERSPECTIVES,
    MAX_TERMS,
    QUERY_AGENT_OUTPUT_SCHEMA,
    PilotCheck,
    PlannedQuery,
    QueryPlan,
    QueryPlanError,
    found_seeds,
    normalise_title,
    plan_from_output,
    plan_from_yaml,
    plan_to_yaml,
)


def _output(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "concepts": [{"name": "LLM", "terms": ["large language model", "LLM"]}],
        "queries": [{"database": "openalex", "query": "LLM", "rationale": "Broad."}],
    }
    output.update(changes)
    return output


VIEWS: list[dict[str, Any]] = [
    {
        "kind": "field",
        "name": "Cognitive science",
        "why": "Studies the same limits as working memory in people.",
        "terms": ["working memory", "discourse comprehension"],
    },
    {"kind": "opposing", "name": "Critiques of benchmarks", "why": "May not say 'reasoning'."},
]


def test_a_plan_names_the_perspectives_its_queries_miss() -> None:
    # H13-1a: kept in the plan, through the file form
    plan = plan_from_output(_output(perspectives=VIEWS), protocol_version=1)
    first, second = plan.perspectives
    assert (first.kind, first.name) == ("field", "Cognitive science")
    assert first.terms == ("working memory", "discourse comprehension")
    assert (second.kind, second.terms) == ("opposing", ())  # terms are optional
    assert plan_from_yaml(plan_to_yaml(plan)) == plan
    assert plan_from_output(_output(perspectives=[]), protocol_version=1).perspectives == ()


def test_a_plan_file_from_before_perspectives_still_loads() -> None:
    old = plan_to_yaml(plan_from_output(_output(), protocol_version=1))
    lines = [line for line in old.splitlines() if not line.startswith("perspectives")]
    assert len(lines) == len(old.splitlines()) - 1  # the field's line is gone
    assert plan_from_yaml("\n".join(lines)).perspectives == ()


@pytest.mark.parametrize(
    "views",
    [
        [{**VIEWS[0], "kind": "rival"}],
        [{**VIEWS[0], "name": "  "}],
        [{**VIEWS[0], "why": ""}],
        [{"kind": "field", "name": "x"}],  # no reason
        [{**VIEWS[0], "terms": [" "]}],
        [{**VIEWS[0], "extra": 1}],
        [VIEWS[0]] * (MAX_PERSPECTIVES + 1),
    ],
)
def test_bad_perspectives_are_refused(views: Any) -> None:
    with pytest.raises(QueryPlanError, match="invalid query agent output"):
        plan_from_output(_output(perspectives=views), protocol_version=1)


def test_output_becomes_an_unchecked_plan() -> None:
    plan = plan_from_output(_output(notes="Short notes."), protocol_version=3)
    assert plan.protocol_version == 3 and plan.notes == "Short notes."
    assert plan.queries[0].check is None and plan.recall is None and plan.seeds == ()


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (_output(concepts=[]), "invalid query agent output"),
        (_output(concepts=[{"name": "x", "terms": []}]), "invalid query agent output"),
        (_output(concepts=[{"name": "x", "terms": ["t"]}] * (MAX_CONCEPTS + 1)), "invalid"),
        (_output(concepts=[{"name": "x", "terms": ["t"] * (MAX_TERMS + 1)}]), "invalid"),
        (_output(queries=[]), "invalid"),
        (_output(queries=[{"database": "google", "query": "x", "rationale": "r"}]), "invalid"),
        (_output(queries=[{"database": "arxiv", "query": "  ", "rationale": "r"}]), "invalid"),
        (_output(queries=[{"database": "arxiv", "query": "x"}]), "invalid"),  # no rationale
        (_output(extra=1), "invalid"),
        (_output(queries=[_output()["queries"][0]] * 2), "one query per database"),
        ("not an object", "invalid"),
    ],
)
def test_bad_output_is_refused(output: Any, message: str) -> None:
    with pytest.raises(QueryPlanError, match=message):
        plan_from_output(output, protocol_version=1)


def test_a_plan_may_hold_several_different_queries_on_a_database() -> None:
    # H13-1b: the agent drafts one per database; a person adds more
    from literate.core.queryplan import MAX_QUERIES_PER_DATABASE, query_key

    base = plan_from_output(_output(), protocol_version=1)
    second = PlannedQuery(database="openalex", query="long context", rationale="Added by dana.")
    plan = QueryPlan(**{**base.model_dump(), "queries": [*base.queries, second]})
    assert [q.database for q in plan.queries] == ["openalex", "openalex"]
    assert plan_from_yaml(plan_to_yaml(plan)) == plan
    same = PlannedQuery(database="openalex", query="  LLM\n")  # the same text, spaced otherwise
    with pytest.raises(ValueError, match="the same query twice on openalex"):
        QueryPlan(**{**base.model_dump(), "queries": [*base.queries, same]})
    assert query_key("openalex", " a\n b ") == ("openalex", "a b")
    many = [
        PlannedQuery(database="arxiv", query=f"q{n}") for n in range(MAX_QUERIES_PER_DATABASE + 1)
    ]
    with pytest.raises(ValueError, match="at most 5 queries on a database; more on arxiv"):
        QueryPlan(**{**base.model_dump(), "queries": many})
    QueryPlan(**{**base.model_dump(), "queries": many[:-1]})  # five is allowed


def test_schema_allows_one_query_per_database_at_most() -> None:
    from literate.connectors.base import FACTORIES

    queries = QUERY_AGENT_OUTPUT_SCHEMA["properties"]["queries"]
    assert queries["maxItems"] == len(FACTORIES)
    assert queries["items"]["properties"]["database"]["enum"] == list(FACTORIES)


def test_yaml_round_trip_with_checks() -> None:
    plan = plan_from_output(_output(), protocol_version=1)
    check = PilotCheck(run_id="pilot-1", status="ok", total=10, returned=5, found_seeds=("p-a",))
    checked = plan.model_copy(
        update={
            "queries": (plan.queries[0].model_copy(update={"check": check}),),
            "seeds": ("p-a", "p-b"),
            "recall": 0.5,
            "missed_seeds": ("p-b",),
        }
    )
    assert plan_from_yaml(plan_to_yaml(checked)) == checked


@pytest.mark.parametrize("text", ["concepts: [", "just a string", "protocol_version: 0\n"])
def test_unreadable_plan_files(text: str) -> None:
    with pytest.raises(QueryPlanError):
        plan_from_yaml(text)


def test_model_refuses_an_unknown_database() -> None:
    with pytest.raises(ValueError, match="unknown database"):
        PlannedQuery(database="google", query="x")
    with pytest.raises(ValueError):
        QueryPlan(protocol_version=1, concepts=(), queries=())


def test_normalise_title() -> None:
    assert normalise_title("  Café: Long-Context_Reasoning!  ") == "cafe long context reasoning"
    assert normalise_title("") == ""


def test_found_seeds_by_doi_any_case_or_title() -> None:
    seeds = [
        PaperRecord(id="a", title="One", doi="10.1/ABC"),
        PaperRecord(id="b", title="Two: a Title of Four Words"),
        PaperRecord(id="c", title="Three", doi="10.1/zzz"),
        PaperRecord(id="d", title="Editorial"),  # too short to match by title alone
    ]
    hits = [
        PaperRecord(id="x", title="Different", doi="https://doi.org/10.1/abc"),
        PaperRecord(id="y", title="two - a title of four words"),
        PaperRecord(id="z", title="Three (different DOI)", doi="10.1/other"),
        PaperRecord(id="w", title="EDITORIAL"),
    ]
    assert found_seeds(seeds, hits) == {"a", "b"}
    assert found_seeds(seeds, []) == set() and found_seeds([], hits) == set()
