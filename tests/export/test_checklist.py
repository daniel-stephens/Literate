"""The PRISMA-ScR checklist filled from the project (H4-8)."""

from __future__ import annotations

import csv
from pathlib import Path

from literate.core.amend import amend_protocol
from literate.core.flow import ProjectFlow
from literate.export.checklist import (
    CHECKLIST_COLUMNS,
    ITEMS,
    NOT_REPORTED,
    ChecklistItem,
    checklist_csv,
    checklist_md,
    prisma_scr_checklist,
)
from literate.export.report import export_all
from literate.runtime.cost import CostTracker
from literate.stages.search import run_searches
from tests.core.test_amend import _text
from tests.export.test_strategy import APPROVER, _searched
from tests.stages.test_review import _to_review
from tests.stages.test_search import HUMAN, SEEDS, Provider, _planned, _to_gather_search


def _items(flow: ProjectFlow) -> dict[int, ChecklistItem]:
    checklist = prisma_scr_checklist(flow.store)
    assert [(i.section, i.topic) for i in checklist.items] == list(ITEMS)
    return {i.number: i for i in checklist.items}


def test_a_searched_project_cites_its_data_and_files(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    items = _items(flow)
    assert len(items) == 22
    assert items[4].status == "reported" and "Review question:" in items[4].recorded
    assert items[4].where == ("questions.v001.yaml",)
    assert items[6].status == "reported" and "I1:" in items[6].recorded
    sources = items[7]
    assert sources.status == "reported" and sources.where[0] == "search_strategy.md"
    assert "openalex (" in sources.recorded and "arxiv (" in sources.recorded
    assert "Citation searching in openalex" in sources.recorded
    assert "Papers uploaded by hand: 1." in sources.recorded
    assert items[8].status == "reported" and "(2 ran)" in items[8].recorded
    assert items[11].status == "reported" and "Q1:" in items[11].recorded
    assert "people check every include and unsure decision." in items[9].recorded
    # no quality appraisal in the scoping bundle: reporting that is the answer
    assert items[12].status == items[16].status == "reported"
    assert "Not done" in items[12].recorded
    assert items[14].where == ("prisma.json", "prisma.md")
    assert "Records from databases:" in items[14].recorded
    for n in (1, 2, 3, 21, 22):
        assert items[n].status == NOT_REPORTED and items[n].where == ()
    assert "'Demo review'" in items[1].recorded


def test_a_new_project_says_not_reported_and_still_exports(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "new", "New review", "scoping")
    items = _items(flow)
    for n in (4, 5, 6, 7, 8, 10, 11, 13, 14, 15, 17, 18, 19, 20):
        assert items[n].status == NOT_REPORTED, n
        assert items[n].recorded.startswith("Not recorded by the project:")
    assert items[9].status == "partly" and "No paper has been screened yet." in items[9].recorded
    files, _ = export_all(flow.store)
    assert files[-2:] == ["prisma_scr_checklist.md", "prisma_scr_checklist.csv"]
    md = flow.store.read_report_artifact("prisma_scr_checklist.md")
    assert md.startswith("# PRISMA-ScR checklist\n") and md.count("| not reported |") >= 14
    rows = list(
        csv.reader(flow.store.read_report_artifact("prisma_scr_checklist.csv").splitlines())
    )
    assert tuple(rows[0]) == CHECKLIST_COLUMNS and len(rows) == 23


def test_amendments_are_listed_with_their_reasons(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)
    text = _text(inclusion=[{"id": "I1", "text": "Evaluates a large language model"}])
    amend_protocol(flow, text, "Narrow to large models.", by=HUMAN)
    item = _items(flow)[5]
    assert item.status == "partly" and item.where == ("questions.v002.yaml",)
    assert "Protocol v2 is the adopted version." in item.recorded
    assert f"v1 to v2 by {HUMAN}: Narrow to large models." in item.recorded
    assert "Registration is not recorded" in item.recorded
    assert "I1: Evaluates a large language model" in _items(flow)[6].recorded


def test_failed_skipped_and_unrun_searches_are_limitations(tmp_path: Path) -> None:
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
    run_searches(flow, Provider())  # scopus has no key: skipped
    flow.approve("gather.search", by=HUMAN)
    from literate.core.flow import plan_runs

    arxiv = next(r for r in plan_runs(flow.store, 1) if r.database == "arxiv")
    (tmp_path / "demo" / "searches" / f"{arxiv.run_id}.json").unlink()  # never ran, as recorded

    items = _items(flow)
    limits = items[20]
    assert limits.status == "partly"
    assert "scopus search skipped: " in limits.recorded and "SCOPUS_API_KEY" in limits.recorded
    assert "arxiv search not run" in limits.recorded
    assert items[8].status == "partly" and "(1 ran)" in items[8].recorded
    assert "openalex (" in items[7].recorded  # only searches that returned records
    assert "scopus" not in items[7].recorded and "arxiv" not in items[7].recorded


def test_skipped_citation_lookups_are_limitations(tmp_path: Path) -> None:
    from typing import Any

    from literate.connectors.base import ConnectorUnavailableError
    from tests.stages.test_snowball import provider

    def no_s2(name: str) -> Any:
        if name == "semantic_scholar":
            raise ConnectorUnavailableError("SEMANTIC_SCHOLAR_API_KEY is not set")
        return provider(name)

    flow = _searched(tmp_path, snowball_provider=no_s2)
    recorded = _items(flow)[20].recorded
    assert "semantic_scholar citations lookups in snowball v1: 0 failed," in recorded


def test_a_systematic_review_gets_a_note_not_a_false_checklist(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "sys", "Systematic", "systematic")
    checklist = prisma_scr_checklist(flow.store)
    assert checklist.items == () and checklist.note is not None
    assert "not implemented yet" in checklist.note and checklist.name != "PRISMA-ScR"
    md = checklist_md(checklist)
    assert checklist.note in md and "| # |" not in md
    assert checklist_csv(checklist) == ",".join(CHECKLIST_COLUMNS) + "\n"


def test_cells_cannot_break_the_table_or_run_as_formulas(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)
    text = _text(review_question="=Which | models\nwork?")
    amend_protocol(flow, text, "Reword.", by=HUMAN)
    checklist = prisma_scr_checklist(flow.store)
    md = checklist_md(checklist)
    (row,) = [line for line in md.splitlines() if line.startswith("| 4 |")]
    assert "=Which \\| models work?" in row and row.count(" | ") == 5
    item4 = next(r for r in csv.reader(checklist_csv(checklist).splitlines()) if r[0] == "4")
    assert item4[4] == "Review question: =Which | models work?"
    first = ChecklistItem(
        number=1, section="Title", topic="Title", status="partly", recorded="=1+1", where=()
    )
    one = checklist.model_copy(update={"items": (first,)})
    assert checklist_csv(one).splitlines()[1].split(",")[4] == "'=1+1"


def test_an_unreadable_snowball_draft_is_a_limitation(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    (tmp_path / "demo" / "searches" / "snowball.v001.yaml").unlink()
    assert "snowball v1 draft could not be read" in _items(flow)[20].recorded
