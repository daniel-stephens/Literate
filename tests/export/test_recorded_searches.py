"""Searches the person ran on each database's own site (#1047) in every export that reports the
search: the appendix (Markdown and CSV), the methods section and both PRISMA checklists."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.queryplan import QUERY_HELP_KIND, Concept, PlannedQuery, QueryPlan, plan_to_yaml
from literate.export.checklist import prisma_scr_checklist
from literate.export.methods import methods
from literate.export.prisma2020 import prisma_2020_checklist
from literate.export.strategy import search_strategy, search_strategy_csv, search_strategy_md

LAID_OUT = "TITLE-ABS-KEY(sleep*)\nAND TITLE-ABS-KEY(memor* | recall)"
"""A Boolean query over two lines, with a | in it: both would break a Markdown table cell."""


def _ran(tmp_path: Path, review_type: str = "scoping") -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "ran", "Ran", review_type)
    plan = QueryPlan(
        protocol_version=1,
        concepts=(Concept(name="sleep", terms=("sleep*",)),),
        queries=(
            PlannedQuery(
                database="scopus",
                query=LAID_OUT,
                retrieved=340,
                searched_on=date(2027, 1, 2),
                recorded_by="dana",
            ),
            PlannedQuery(database="openalex", query="sleep"),  # not run yet
        ),
    )
    flow.store.write_version(QUERY_HELP_KIND, plan_to_yaml(plan))
    return flow


def test_a_query_over_several_lines_or_with_a_pipe_is_fenced_not_put_in_a_table(
    tmp_path: Path,
) -> None:
    md = search_strategy_md(search_strategy(_ran(tmp_path).store))
    assert "### Scopus" in md and "| Records retrieved | 340 |" in md
    assert f"```\n{LAID_OUT}\n```" in md
    assert "| Date of search | 2027-01-02 |" in md and "| Recorded by | dana |" in md
    assert not any(line.startswith("| ") and "memor*" in line for line in md.splitlines())


def test_a_plan_that_cannot_be_read_is_said_in_the_appendix_and_the_csv(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "bad", "Bad", "scoping")
    flow.store.write_version(QUERY_HELP_KIND, "concepts: [\n")
    strategy = search_strategy(flow.store)
    assert strategy.recorded == () and strategy.recorded_unreadable
    assert "The latest query plan could not be read" in search_strategy_md(strategy)
    rows = search_strategy_csv(strategy).splitlines()
    assert any(r.startswith("recorded,") and "query plan could not be read" in r for r in rows)


def test_the_methods_section_lists_the_recorded_searches(tmp_path: Path) -> None:
    text, _numbers = methods(_ran(tmp_path).store)
    assert "ran these queries on each database's own site" in text
    assert "- Scopus, searched on 2027-01-02:" in text and "records. Query: `" in text
    assert "No database search was recorded" not in text


def test_both_checklists_report_the_recorded_search(tmp_path: Path) -> None:
    scr = {i.number: i for i in prisma_scr_checklist(_ran(tmp_path / "scr").store).items}
    assert scr[8].status == "reported" and "run on the databases' own sites" in scr[8].recorded
    assert "Scopus (2027-01-02)" in scr[7].recorded
    prisma = {
        i.item: i for i in prisma_2020_checklist(_ran(tmp_path / "sr", "systematic").store).items
    }
    assert (
        prisma["7"].status == "reported"
        and "run on the databases' own sites" in prisma["7"].recorded
    )
    assert "Scopus (searched 2027-01-02, 340 records retrieved)" in prisma["6"].recorded


def _recorded_and_imported(tmp_path: Path) -> ProjectFlow:
    """The Scopus query recorded (70 records) and its export imported too (#1051 R2-1)."""
    from literate.ingest.imports import import_export
    from tests.ingest.test_imports import FIXTURES, SCOPUS
    from tests.ingest.test_upload import HUMAN, _to_upload

    flow = ProjectFlow.create(tmp_path, "both", "Both", "systematic")
    _to_upload(flow)
    import_export(flow, "scopus.ris", (FIXTURES / "scopus.ris").read_bytes(), SCOPUS, by=HUMAN)
    plan = QueryPlan(
        protocol_version=1,
        concepts=(Concept(name="screening", terms=("screening",)),),
        queries=(
            PlannedQuery(database="scopus", query=SCOPUS.query, retrieved=70),
            PlannedQuery(
                database="web_of_science", query="TS=(x)", retrieved=9, searched_on=date(2027, 1, 2)
            ),
        ),
    )
    flow.store.write_version(QUERY_HELP_KIND, plan_to_yaml(plan))
    return flow


def test_a_search_recorded_and_imported_is_reported_once(tmp_path: Path) -> None:
    flow = _recorded_and_imported(tmp_path)
    strategy = search_strategy(flow.store)
    assert [(r.database, r.imported) for r in strategy.recorded] == [
        ("Scopus", True),
        ("Web of Science", False),
    ]
    assert "| Also imported | yes: its export is listed below, counted once |" in (
        search_strategy_md(strategy)
    )
    text, _ = methods(flow.store)
    assert "- Web of Science, searched on 2027-01-02:" in text
    assert (
        "70 records" not in text and "- Scopus, searched on [2026-12-01]" in text
    )  # import reports it
    items = {i.item: i for i in prisma_2020_checklist(flow.store).items}
    assert "1 search(es) run on the databases' own sites" in items["7"].recorded
    assert "1 imported search(es)" in items["7"].recorded


def test_the_scoping_checklist_says_an_undated_or_unreadable_recorded_search(
    tmp_path: Path,
) -> None:
    """#1051 R2-2: an undated recorded search is partly reported; an unreadable plan is said."""
    flow = ProjectFlow.create(tmp_path, "nodate", "No date", "scoping")
    plan = QueryPlan(
        protocol_version=1,
        concepts=(Concept(name="sleep", terms=("sleep*",)),),
        queries=(PlannedQuery(database="scopus", query="TITLE-ABS-KEY(sleep*)", retrieved=5),),
    )
    flow.store.write_version(QUERY_HELP_KIND, plan_to_yaml(plan))
    items = {i.number: i for i in prisma_scr_checklist(flow.store).items}
    assert items[7].status == "partly" and "date not recorded" in items[7].recorded
    assert items[8].status == "partly" and "0 with a date" in items[8].recorded
    broken = ProjectFlow.create(tmp_path / "b", "broken", "Broken", "scoping")
    broken.store.write_version(QUERY_HELP_KIND, "concepts: [\n")
    items = {i.number: i for i in prisma_scr_checklist(broken.store).items}
    assert "The latest query plan could not be read" in items[8].recorded
    assert "The latest query plan could not be read" in items[7].recorded
