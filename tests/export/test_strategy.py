"""The search-strategy appendix (H4-7): every query, database, date and count, from the log."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from literate.connectors.base import ConnectorUnavailableError
from literate.core.flow import ProjectFlow, plan_runs
from literate.core.models import Event
from literate.core.snowball import draft_from_yaml
from literate.export.report import export_all
from literate.export.strategy import (
    NOT_RUN,
    STRATEGY_COLUMNS,
    _n,
    _plan_md,
    _rounds_note,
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


def _searched(
    tmp_path: Path, *, snowball: bool = True, snowball_provider: Any = provider
) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    # one seed came in through an upload (the event ingest writes), so the upload count is not 0
    flow.store.append(
        "events",
        Event(kind="ingest.done", stage="gather.upload", by=HUMAN, data={"paper_id": "p-doi"}),
    )
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    if snowball:
        runtime = FakeRuntime([FakeTurn.final(_selection(GO))], tracker)
        assert run_snowball(flow, runtime, tracker, provider=snowball_provider, limit=3).ok
        flow.approve("gather.snowball", by=HUMAN)
    return flow


def test_the_appendix_lists_the_perspectives_the_plan_names(tmp_path: Path) -> None:
    # H13-1a: what the search did not cover, as the query agent named it
    from tests.stages.test_search import VIEWS

    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker, perspectives=VIEWS)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    strategy = search_strategy(flow.store)
    assert [v.name for v in strategy.plans[0].perspectives] == [
        "Cognitive science",
        "Critiques of benchmarks",
    ]
    text = search_strategy_md(strategy)
    assert (
        "Perspectives the query agent named as missing from the queries it drafted (before any "
        "edit by a person):" in text
    )
    assert (
        "- Another field's terms: Cognitive science. Studies the same limits as working memory "
        "in people. Terms: `working memory`; `discourse comprehension`." in text
    )
    assert "- An opposing view: Critiques of benchmarks. May not say 'reasoning'." in text


def test_two_queries_on_one_database_are_each_a_search_in_the_appendix(tmp_path: Path) -> None:
    # H13-1b: a run belongs to its query, not to its database
    from literate.stages.search import PlanChanges, QueryChange, edit_query_plan

    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    _planned(flow, CostTracker(flow.store, budget_usd=5.0))
    own = PlanChanges(queries=(QueryChange(database="arxiv", query="ti:benchmark"),))
    edit_query_plan(flow, own, by=HUMAN, provider=Provider())
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    (plan,) = search_strategy(flow.store).plans
    assert [(s.database, s.query, s.status) for s in plan.searches] == [
        ("openalex", '("large language model" OR LLM) AND "long context"', "ok"),
        ("arxiv", 'all:"long context" AND all:reasoning', "ok"),
        ("arxiv", "ti:benchmark", "ok"),
    ]
    runs = {s.run_id for s in plan.searches}
    assert len(runs) == 3  # each query has its own run
    text = search_strategy_md(search_strategy(flow.store))
    assert "ti:benchmark" in text and 'all:"long context" AND all:reasoning' in text


def test_every_planned_database_with_its_query_date_counts_and_approvers(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    strategy = search_strategy(flow.store)
    (plan,) = strategy.plans
    assert plan.perspectives == () and "Perspectives the query agent" not in search_strategy_md(
        strategy
    )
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
    assert "Failed " in (md := search_strategy_md(search_strategy(flow.store)))
    assert "HTTP 404" in md  # the reason reaches the appendix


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
    assert found.shown is not None and 0 < found.shown <= (found.candidates or 0)
    assert (
        f"Candidates found (not yet in the library): {found.candidates}, of which "
        f"{found.shown} were shown to the agent; selected: 1; added after removing duplicates: 1."
    ) in md
    assert strategy.identification.records_from_uploads == 1
    assert "Papers uploaded by hand: 1." in md and "| Uploaded by hand | 1 |" in md
    assert "`large language model`; `LLM`" in md  # terms as code: wildcards survive


def test_approvers_are_who_approved_not_who_retried_a_failed_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())

    def full_disk(_: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "write_paper", full_disk)
    flow.approve("gather.search", by=HUMAN)  # approved; the merge fails
    monkeypatch.undo()
    assert flow.retry_merges(by="sam") == [("plan_version", 1, True)]
    (plan,) = search_strategy(flow.store).plans
    assert (plan.queries_approved_by, plan.results_approved_by) == (APPROVER, HUMAN)


def test_why_lookups_were_skipped_is_reported(tmp_path: Path) -> None:
    def no_s2(name: str) -> Any:
        if name == "semantic_scholar":
            raise ConnectorUnavailableError("SEMANTIC_SCHOLAR_API_KEY is not set")
        return provider(name)

    flow = _searched(tmp_path, snowball_provider=no_s2)
    (found,) = search_strategy(flow.store).citation_searches
    s2 = [lk for lk in found.lookups if lk.database == "semantic_scholar"]
    assert s2 and all(lk.ok == 0 and lk.skipped > 0 for lk in s2)
    md = search_strategy_md(search_strategy(flow.store))
    assert "Why lookups failed or were skipped:" in md
    n = s2[0].skipped
    assert f"- semantic_scholar citations: SEMANTIC_SCHOLAR_API_KEY is not set ({n})" in md


def test_a_missing_snowball_draft_or_lookup_run_does_not_stop_the_export(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    (found,) = search_strategy(flow.store).citation_searches
    searches = tmp_path / "demo" / "searches"
    draft = draft_from_yaml(flow.store.read_version("snowball", 1))
    (searches / f"{draft.lookups[0]}.json").unlink()
    (one_less,) = search_strategy(flow.store).citation_searches
    assert one_less.unreadable_runs == 1
    assert "1 lookup run could not be read and is left out." in search_strategy_md(
        search_strategy(flow.store)
    )
    (row,) = [
        r
        for r in _rows(search_strategy_csv(search_strategy(flow.store)))
        if r["source"] == "snowball"
    ]
    assert (row["status"], row["records"]) == ("merged", str(found.added))
    assert row["reason"] == "1 lookup run(s) could not be read and are left out"
    (searches / "snowball.v001.yaml").unlink()
    (gone,) = search_strategy(flow.store).citation_searches
    assert gone.draft_missing == "no snowball version 1" and gone.added == found.added
    md = search_strategy_md(search_strategy(flow.store))
    assert "### Snowball v1 (protocol not recorded)" in md
    assert "The snowball draft could not be read (no snowball version 1)" in md
    rows = _rows(search_strategy_csv(search_strategy(flow.store)))
    (row,) = [r for r in rows if r["source"] == "snowball"]  # the round is not left out
    assert (row["version"], row["status"], row["records"]) == (
        "1",
        "not recorded",
        str(found.added),
    )
    assert row["reason"] == "draft could not be read (no snowball version 1)"
    assert not [r for r in rows if r["source"] in ("references", "citations")]
    files, _ = export_all(flow.store)
    assert "search_strategy.md" in files


def test_rounds_note_follows_the_number_of_rounds() -> None:
    assert _rounds_note(0) is None
    assert "is one round" in (_rounds_note(1) or "")
    two = _rounds_note(2) or ""
    assert "ran 2 rounds" in two and "earlier rounds added" in two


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
    assert f"| Uploaded by hand | {ident['records_from_uploads']} |" in md


def test_without_snowballing_or_any_search_it_says_so(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    md = search_strategy_md(search_strategy(flow.store))
    assert "No citation searching (snowballing) was added to the library." in md
    assert "Citation searching is one round" not in md and "Citation searching ran" not in md

    fresh = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    strategy = search_strategy(fresh.store)
    assert strategy.plans == () and strategy.citation_searches == ()
    md = search_strategy_md(strategy)
    assert "No database search was run" in md and "Papers uploaded by hand: 0." in md


def test_a_run_written_before_limits_were_recorded_says_so(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    for run in plan_runs(flow.store, 1):
        flow.store.write_search_run(run.model_copy(update={"limit": None}))
    md = search_strategy_md(search_strategy(flow.store))
    assert "limit not recorded" in md


def test_a_query_with_backticks_cannot_close_its_code_block() -> None:
    from literate.export.strategy import DatabaseSearch, _search_md

    lines = _search_md(
        DatabaseSearch(database="arxiv", query="a ``` b", status=NOT_RUN, reason="x")
    )
    assert lines[4] == "````text" and lines[6] == "````"


def test_a_missing_plan_file_still_lists_the_runs(tmp_path: Path) -> None:
    """Found on a real project: the runs and the merge were recorded but plan.v001.yaml is gone."""
    flow = _searched(tmp_path, snowball=False)
    (tmp_path / "demo" / "searches" / "plan.v001.yaml").unlink()
    strategy = search_strategy(flow.store)
    assert strategy.identification.missing_plans == (1,)  # #304's counts from the merge event
    (plan,) = strategy.plans
    assert plan.plan_missing == "no query_plan version 1" and plan.concepts == ()
    assert {(s.database, s.status, s.records) for s in plan.searches} == {
        ("openalex", "ok", 3),
        ("arxiv", "ok", 3),
    }
    md = search_strategy_md(strategy)
    assert "The plan file could not be read (no query_plan version 1)" in md
    rows = _rows(search_strategy_csv(strategy))
    (row,) = [r for r in rows if r["source"] == "plan"]
    assert (row["version"], row["status"]) == ("1", "not recorded")
    assert row["reason"] == "plan file missing (no query_plan version 1)"
    assert len([r for r in rows if r["source"] == "database"]) == len(plan.searches)
    assert f"| Retrieved from databases | {strategy.identification.records_from_databases} |" in md
    files, _ = export_all(flow.store)  # Export now works on such a project
    assert "search_strategy.md" in files


def test_a_plan_with_no_file_and_no_runs_left_says_so(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    searches = tmp_path / "demo" / "searches"
    for path in searches.glob("full-*.json"):
        path.unlink()
    (searches / "plan.v001.yaml").unlink()
    (plan,) = search_strategy(flow.store).plans
    assert plan.protocol_version is None and plan.searches == ()
    md = search_strategy_md(search_strategy(flow.store))
    assert "### Query plan v1 (protocol not recorded)" in md
    assert "No full run of this plan was found." in md
    (row,) = [
        r for r in _rows(search_strategy_csv(search_strategy(flow.store))) if r["source"] == "plan"
    ]
    assert row["reason"] == (
        "plan file missing (no query_plan version 1); no full run of this plan was found"
    )


def test_a_plan_without_known_papers_says_no_seed_check_was_possible(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    (plan,) = search_strategy(flow.store).plans
    md = "\n".join(_plan_md(plan.model_copy(update={"seeds": 0, "missed_seeds": ()})))
    assert "Seed check: no known papers were given." in md
    missing = plan.model_copy(update={"seeds": 0, "plan_missing": "no query plan version 1"})
    assert "no known papers were given" not in "\n".join(_plan_md(missing))


def _rows(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(text.splitlines())
    assert tuple(reader.fieldnames or ()) == STRATEGY_COLUMNS
    return list(reader)


def test_csv_has_a_row_per_database_search_with_its_query_time_and_counts(
    tmp_path: Path,
) -> None:
    flow = _searched(tmp_path)
    rows = _rows(search_strategy_csv(search_strategy(flow.store)))
    runs = {r.database: r for r in plan_runs(flow.store, 1)}
    db = [r for r in rows if r["source"] == "database"]
    assert [r["database"] for r in db] == ["openalex", "arxiv"]
    assert not [r for r in rows if r["source"] == "plan"]  # its file was read and it ran
    for r in db:
        run = runs[r["database"]]
        assert r["query"] == run.query and r["searched_at"] == run.time.isoformat()
        assert (r["version"], r["protocol_version"], r["status"]) == ("1", "1", "ok")
        assert (r["limit"], r["run_id"], r["approved_by"]) == (
            str(FULL_LIMIT),
            run.run_id,
            APPROVER,
        )
    assert (db[0]["records"], db[0]["database_total"]) == ("3", "287135")


def test_csv_lists_a_query_that_never_ran_and_why_one_was_skipped(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    queries = [
        {"database": "openalex", "query": "llm", "rationale": "Broad."},
        {"database": "scopus", "query": "TITLE-ABS-KEY(llm)", "rationale": "Indexed venues."},
        {"database": "arxiv", "query": "=all:llm", "rationale": "Preprints."},
    ]
    _planned(flow, tracker, queries=queries)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    arxiv = next(r for r in plan_runs(flow.store, 1) if r.database == "arxiv")
    (tmp_path / "demo" / "searches" / f"{arxiv.run_id}.json").unlink()

    text = search_strategy_csv(search_strategy(flow.store))
    by_db = {r["database"]: r for r in _rows(text) if r["source"] == "database"}
    assert list(by_db) == ["openalex", "scopus", "arxiv"]
    assert by_db["scopus"]["status"] == "skipped"
    assert "SCOPUS_API_KEY" in by_db["scopus"]["reason"]
    not_run = by_db["arxiv"]
    assert (not_run["status"], not_run["searched_at"], not_run["records"]) == (NOT_RUN, "", "")
    assert not_run["query"] == "'=all:llm"  # stored as text, not run as a formula


def test_csv_citation_rows_give_counts_reasons_and_limits_and_uploads(tmp_path: Path) -> None:
    def no_s2(name: str) -> Any:
        if name == "semantic_scholar":
            raise ConnectorUnavailableError("SEMANTIC_SCHOLAR_API_KEY is not set")
        return provider(name)

    flow = _searched(tmp_path, snowball_provider=no_s2)
    strategy = search_strategy(flow.store)
    (found,) = strategy.citation_searches
    rows = _rows(search_strategy_csv(strategy))
    cited = [r for r in rows if r["source"] in ("references", "citations")]
    assert len(cited) == len(found.lookups) == 4
    for lk in found.lookups:
        (r,) = [c for c in cited if (c["database"], c["source"]) == (lk.database, lk.direction)]
        assert r["status"] == f"ok {lk.ok}; failed {lk.failed}; skipped {lk.skipped}"
        assert (r["version"], r["records"], r["limit"]) == ("1", str(lk.records), "3")
        assert r["approved_by"] == HUMAN
        if lk.database == "semantic_scholar":
            assert r["reason"] == f"SEMANTIC_SCHOLAR_API_KEY is not set ({lk.skipped})"
    (upload,) = [r for r in rows if r["source"] == "upload"]
    assert upload["status"] == ""  # no upload run has a status
    (round_row,) = [r for r in rows if r["source"] == "snowball"]
    assert (round_row["status"], round_row["records"]) == ("merged", str(found.added))
    assert round_row["reason"] == ""
    export_all(flow.store)
    ident = json.loads(flow.store.read_report_artifact("prisma.json"))["identification"]
    assert upload["records"] == "1" == str(ident["records_from_uploads"])
    written = flow.store.read_report_artifact("search_strategy.csv")
    assert written == search_strategy_csv(search_strategy(flow.store))


def test_counts_of_one_read_in_the_singular(tmp_path: Path) -> None:
    assert (_n(1, "record"), _n(0, "record"), _n(3, "known paper")) == (
        "1 record",
        "0 records",
        "3 known papers",
    )
    flow = _searched(tmp_path, snowball=False)
    (plan,) = search_strategy(flow.store).plans
    md = "\n".join(_plan_md(plan.model_copy(update={"seeds": 1, "missed_seeds": ()})))
    assert "Seed check: 1 known paper," in md
