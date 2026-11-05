"""The search-strategy appendix (H4-7): every query, database, date and count, from the log."""

from __future__ import annotations

import csv
import json
from io import StringIO
from pathlib import Path

import pytest

from literate.core.flow import ProjectFlow, plan_runs
from literate.export.report import export_all
from literate.export.strategy import (
    NOT_RUN,
    STRATEGY_COLUMNS,
    search_strategy,
    search_strategy_csv,
    search_strategy_md,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.search import FULL_LIMIT, run_searches
from literate.stages.snowball import run_snowball
from tests.stages.test_search import HUMAN, SEEDS, Provider, _planned, _to_gather_search
from tests.stages.test_snowball import GO, _selection, provider

APPROVER = "rosa"  # approves the queries; HUMAN approves the results and the snowball


def _searched(tmp_path: Path, *, snowball: bool = True) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    if snowball:
        runtime = FakeRuntime([FakeTurn.final(_selection(GO))], tracker)
        assert run_snowball(flow, runtime, tracker, provider=provider, limit=3).ok
        flow.approve("gather.snowball", by=HUMAN)
    return flow


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(text)))


def test_every_planned_database_with_its_query_date_counts_and_approvers(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    strategy = search_strategy(flow.store)
    (plan,) = strategy.plans
    assert (plan.plan_version, plan.protocol_version) == (1, 1)
    assert (plan.queries_approved_by, plan.results_approved_by) == (APPROVER, HUMAN)
    assert [name for name, _ in plan.concepts] == [
        "large language models",
        "long-context reasoning",
    ]
    assert plan.seeds == 3 and plan.missed_seeds == ("p-missed",)
    runs = {r.database: r for r in plan_runs(flow.store, 1)}
    assert [(s.database, s.status, s.records, s.total, s.limit) for s in plan.searches] == [
        ("openalex", "ok", 3, 287135, FULL_LIMIT),
        ("arxiv", "ok", 3, 982, FULL_LIMIT),
    ]
    for s in plan.searches:
        assert s.query == runs[s.database].query and s.time == runs[s.database].time

    md = search_strategy_md(strategy)
    assert "### Query plan v1 (protocol v1)" in md
    assert f"Queries approved by {APPROVER}; results approved by {HUMAN}." in md
    assert '("large language model" OR LLM) AND "long context"' in md  # the exact query
    when = runs["openalex"].time.strftime("%Y-%m-%d %H:%M")
    assert f"Searched {when}: 3 records retrieved of 287135 reported; limit 100" in md
    assert "Seed check: 3 known papers, recall 67%; missed: p-missed." in md

    rows = _rows(search_strategy_csv(strategy))
    assert list(rows[0]) == list(STRATEGY_COLUMNS)
    openalex = next(r for r in rows if r["source"] == "database" and r["database"] == "openalex")
    assert openalex["query"] == runs["openalex"].query
    assert openalex["searched_at"] == runs["openalex"].time.isoformat()
    assert (openalex["records"], openalex["database_total"], openalex["limit"]) == (
        "3",
        "287135",
        "100",
    )
    assert (openalex["approved_by"], openalex["run_id"]) == (APPROVER, runs["openalex"].run_id)


def test_failed_skipped_and_never_run_databases_are_listed_with_why(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    queries = [
        {"database": "openalex", "query": "llm", "rationale": "Broad."},
        {"database": "scopus", "query": "TITLE-ABS-KEY(llm)", "rationale": "Indexed venues."},
        {"database": "arxiv", "query": "all:llm", "rationale": "Preprints."},
    ]
    _planned(flow, tracker, queries=queries)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())  # scopus has no key: a skipped run
    flow.approve("gather.search", by=HUMAN)
    arxiv = next(r for r in plan_runs(flow.store, 1) if r.database == "arxiv")
    (tmp_path / "demo" / "searches" / f"{arxiv.run_id}.json").unlink()  # its record is gone

    (plan,) = search_strategy(flow.store).plans
    by_db = {s.database: s for s in plan.searches}
    assert list(by_db) == ["openalex", "scopus", "arxiv"]  # plan order, none left out
    assert by_db["scopus"].status == "skipped" and "SCOPUS_API_KEY" in (
        by_db["scopus"].reason or ""
    )
    assert by_db["arxiv"].status == NOT_RUN and by_db["arxiv"].query == "all:llm"
    md = search_strategy_md(search_strategy(flow.store))
    assert "Skipped " in md and "SCOPUS_API_KEY is not set" in md
    assert "#### arxiv\n\nNot run: no run of this query was recorded." in md


def test_failed_run_reports_its_reason(tmp_path: Path) -> None:
    from tests.stages.test_search import _Flaky

    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, _Flaky())
    flow.approve("gather.search", by=HUMAN)
    (plan,) = search_strategy(flow.store).plans
    arxiv = next(s for s in plan.searches if s.database == "arxiv")
    assert arxiv.status == "failed" and "HTTP 404" in (arxiv.reason or "")
    assert "Failed " in search_strategy_md(search_strategy(flow.store))


def test_citation_searching_and_uploads_are_reported(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    strategy = search_strategy(flow.store)
    (found,) = strategy.citation_searches
    assert found.snowball_version == 1 and found.approved_by == HUMAN
    assert found.seed_papers > 0 and found.selected == 1 and found.added == 1
    pairs = {(lk.database, lk.direction) for lk in found.lookups}
    assert pairs == {
        (db, d) for db in ("openalex", "semantic_scholar") for d in ("references", "citations")
    }
    assert all(lk.limits == (3,) for lk in found.lookups)  # the limit the round asked for
    md = search_strategy_md(strategy)
    assert "### Snowball v1 (protocol v1)" in md
    assert (
        f"Looked up from {found.seed_papers} library papers; selection approved by {HUMAN}." in md
    )
    assert "selected: 1; added after removing duplicates: 1." in md
    rows = _rows(search_strategy_csv(strategy))
    assert {r["source"] for r in rows} == {"database", "references", "citations", "upload"}


def test_counts_match_prisma_json(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    export_all(flow.store)
    ident = json.loads(flow.store.read_report_artifact("prisma.json"))["identification"]
    md = flow.store.read_report_artifact("search_strategy.md")
    assert f"| Retrieved from databases | {ident['records_from_databases']} |" in md
    assert f"| Duplicates removed | {ident['duplicates_removed']} |" in md
    assert (
        f"| Left after duplicates were removed | {ident['records_after_duplicates_removed']} |"
        in md
    )
    assert f"| Added by citation searching | {ident['records_from_citation_searching']} |" in md
    upload = next(
        r
        for r in _rows(flow.store.read_report_artifact("search_strategy.csv"))
        if r["source"] == "upload"
    )
    assert upload["records"] == str(ident["records_from_uploads"])


def test_without_snowballing_or_any_search_it_says_so(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    md = search_strategy_md(search_strategy(flow.store))
    assert "No citation searching (snowballing) was added to the library." in md

    fresh = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    strategy = search_strategy(fresh.store)
    assert strategy.plans == () and strategy.citation_searches == ()
    md = search_strategy_md(strategy)
    assert "No database search was run" in md and "Papers uploaded by hand: 0." in md
    rows = _rows(search_strategy_csv(strategy))
    assert [r["source"] for r in rows] == ["upload"]


def test_a_run_written_before_limits_were_recorded_says_so(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    for run in plan_runs(flow.store, 1):
        flow.store.write_search_run(run.model_copy(update={"limit": None}))
    md = search_strategy_md(search_strategy(flow.store))
    assert "limit not recorded" in md


@pytest.mark.parametrize("query", ["=HYPERLINK(1)", "+llm"])
def test_csv_cells_that_look_like_formulas_are_kept_as_text(tmp_path: Path, query: str) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(
        flow,
        tracker,
        queries=[
            {"database": "openalex", "query": query, "rationale": "x"},
            {"database": "arxiv", "query": "all:llm", "rationale": "x"},
        ],
    )
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    row = next(
        r
        for r in _rows(search_strategy_csv(search_strategy(flow.store)))
        if r["database"] == "openalex"
    )
    assert row["query"] == "'" + query


def test_a_query_with_backticks_cannot_close_its_code_block() -> None:
    from literate.export.strategy import DatabaseSearch, _search_md

    lines = _search_md(
        DatabaseSearch(database="arxiv", query="a ``` b", status=NOT_RUN, reason="x")
    )
    assert lines[4] == "````text" and lines[6] == "````"


def test_a_missing_plan_file_still_gives_the_counts_and_the_runs(tmp_path: Path) -> None:
    """Found on a real project: the runs and the merge were recorded but plan.v001.yaml is gone."""
    from literate.core.prisma import identification

    flow = _searched(tmp_path, snowball=False)
    before = identification(flow.store)
    (tmp_path / "demo" / "searches" / "plan.v001.yaml").unlink()
    after = identification(flow.store)  # the PRISMA counts do not need the plan file
    assert set(after.databases) == set(before.databases)  # in run order now, not plan order
    assert after.model_copy(update={"databases": before.databases}) == before
    (plan,) = search_strategy(flow.store).plans
    assert plan.plan_missing == "no query_plan version 1" and plan.concepts == ()
    assert {(s.database, s.status, s.records) for s in plan.searches} == {
        ("openalex", "ok", 3),
        ("arxiv", "ok", 3),
    }
    md = search_strategy_md(search_strategy(flow.store))
    assert "The plan file could not be read (no query_plan version 1)" in md
    export_all(flow.store)  # Export now works on such a project
