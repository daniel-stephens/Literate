"""The PRISMA-ScR checklist filled from the project (H4-8)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from literate.connectors.base import ConnectorError, ConnectorUnavailableError
from literate.core.amend import amend_protocol
from literate.core.flow import ProjectFlow, plan_runs
from literate.core.snowball import draft_from_yaml
from literate.export.checklist import (
    CHECKLIST_COLUMNS,
    ITEMS,
    NOT_REPORTED,
    Checklist,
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
from tests.export.test_tables import HUMAN as PERSON
from tests.export.test_tables import _answer, _decide, _flow, _screened
from tests.stages.test_review import _to_review
from tests.stages.test_search import HUMAN, SEEDS, Provider, _Flaky, _planned, _to_gather_search
from tests.stages.test_snowball import provider


def _items(flow: ProjectFlow) -> dict[int, ChecklistItem]:
    checklist = prisma_scr_checklist(flow.store)
    assert [(i.section, i.topic) for i in checklist.items] == list(ITEMS)
    return {i.number: i for i in checklist.items}


def test_a_searched_project_cites_its_data_and_files(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    items = _items(flow)
    assert len(items) == 22
    assert items[4].status == "reported" and "Review question:" in items[4].recorded
    assert items[4].where == ("protocol/questions.v001.yaml",)
    assert items[6].status == "reported" and "I1:" in items[6].recorded
    sources = items[7]
    assert sources.status == "reported" and sources.where[0] == "search_strategy.md"
    assert "openalex (" in sources.recorded and "arxiv (" in sources.recorded
    assert "Citation searching in openalex" in sources.recorded
    assert "Papers uploaded by hand: 1." in sources.recorded
    assert items[8].status == "reported" and "(2 ran)" in items[8].recorded
    assert items[11].status == "reported" and "Q1:" in items[11].recorded
    assert "people must check every include and unsure decision." in items[9].recorded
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
    assert item.status == "partly" and item.where == ("protocol/questions.v002.yaml",)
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


def test_a_project_screened_by_people_does_not_claim_an_agent_did(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)  # people screened every paper and labelled the calibration sample
    selection = _items(flow)[9]
    assert selection.status == "reported" and selection.where == ("screening.csv",)
    assert "0 by the agent and checked by a person, 0 by the agent alone, 4 by people only" in (
        selection.recorded
    )
    assert "an agent screened" not in selection.recorded
    assert "people labelled 4 of 4 papers; the agent did not screen them" in selection.recorded
    assert "not yet labelled" not in selection.recorded


def test_answers_report_and_calibration_fill_their_items(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)  # p-a by the agent, p-b overturned by a person, p-c excluded, p-d waiting
    for paper in ("p-a", "p-b"):
        _answer(flow, paper, "Q1", "review-agent")
        _answer(flow, paper, "Q2", "review-agent", answer="yes")
    _answer(flow, "p-b", "Q1", PERSON)
    items = _items(flow)
    nine = items[9]
    assert nine.status == "partly"  # p-d is still to screen
    assert "Calibration on 1 of " in nine.recorded and "agreement 0%" in nine.recorded
    assert "1 papers are still to screen." in nine.recorded
    ten = items[10]
    assert (ten.status, ten.where) == ("reported", ("charting.csv",))
    assert "Final answers: 1 from people, 3 from the agent." in ten.recorded
    fourteen = items[14]
    assert fourteen.status == "partly" and "excluded: 1 (E1 1)" in fourteen.recorded
    assert "unsure: 0; still to screen: 1; included: 2." in fourteen.recorded
    for n in (15, 17):
        assert items[n].status == "reported" and "2 of 2 included papers" in items[n].recorded
    assert items[15].where == ("charting.csv",) and items[17].where == ("charting.csv",)
    for n in (13, 18, 19):
        assert items[n].status == NOT_REPORTED and "no report" in items[n].recorded

    flow.store.write_version("report", "# Report\n")
    items = _items(flow)
    for n in (13, 18):
        assert items[n].status == "partly" and items[n].where == ("report.v001.md",)
        assert items[n].recorded.endswith("The report is not signed off yet.")
    assert items[17].where == ("charting.csv", "report.v001.md")
    assert items[19].status == NOT_REPORTED and items[19].where == ("report.v001.md",)
    assert "overview is a starting point" in items[19].recorded

    flow.store.update_meta(current_stage="done", stage_status="approved")
    items = _items(flow)
    assert items[13].status == items[18].status == "reported"
    assert "not signed off" not in items[13].recorded


def test_people_only_answers_say_so(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)
    _answer(flow, "p-a", "Q1", PERSON)
    ten = _items(flow)[10]
    assert ten.status == "partly"  # p-a is missing Q2 and p-b has no answers
    assert ten.recorded.startswith("People answered the extract questions (1 final answers).")
    assert "2 included papers are not fully charted yet." in ten.recorded
    assert "agent" not in ten.recorded


def test_agent_only_answers_and_partial_charting(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)
    _answer(flow, "p-a", "Q1", "review-agent")
    _answer(flow, "p-a", "Q2", "review-agent", answer="yes")
    items = _items(flow)
    for n in (10, 15, 17):
        assert items[n].status == "partly", n
    assert "1 of 2 included papers" in items[15].recorded
    _answer(flow, "p-b", "Q1", "review-agent")
    _answer(flow, "p-b", "Q2", "review-agent", answer="no")
    items = _items(flow)
    assert items[10].status == items[15].status == items[17].status == "reported"
    assert "no person changed an answer (4 final answers)" in items[10].recorded


def test_an_unlabelled_calibration_sample_says_so(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    for paper in ("p-a", "p-b", "p-c"):
        _decide(flow, paper, "include", "I1,I2", "filter-agent")
    selection = _items(flow)[9].recorded
    assert "papers, not yet labelled." in selection and "3 by the agent alone" in selection


def test_a_failed_search_and_failed_lookups_are_limitations(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _planned(flow, tracker)
    flow.approve_queries(by=APPROVER)
    run_searches(flow, _Flaky())
    flow.approve("gather.search", by=HUMAN)
    limits = _items(flow)[20].recorded
    assert "arxiv search failed: " in limits and "HTTP 404" in limits

    def s2_down(name: str) -> Any:
        if name == "semantic_scholar":
            raise ConnectorError("semantic_scholar: HTTP 429 Too Many Requests")
        return provider(name)

    flow = _searched(tmp_path / "second", snowball_provider=s2_down)
    limits = _items(flow)[20].recorded
    assert "semantic_scholar citations lookups in snowball v1: 7 failed, 0 skipped (" in limits
    assert "HTTP 429 Too Many Requests (7)" in limits  # the reason, with how often


def test_a_mismatched_type_and_settings_get_the_note(tmp_path: Path) -> None:
    for review_type, bundle in (("scoping", "systematic"), ("systematic", "scoping")):
        flow = ProjectFlow.create(tmp_path / bundle, "x", "X", review_type, settings_bundle=bundle)
        checklist = prisma_scr_checklist(flow.store)
        assert checklist.items == () and checklist.note is not None
        assert f"This {review_type} review uses the {bundle} settings" in checklist.note
        if bundle == "scoping":  # PRISMA-ScR is implemented; the type is what does not match
            assert "not implemented" not in checklist.note
            assert "change the review type or the settings" in checklist.note
        else:
            assert "That checklist is not implemented yet" in checklist.note


def test_citation_searching_is_named_when_its_lookups_cannot_be_read(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    (tmp_path / "demo" / "searches" / "snowball.v001.yaml").unlink()
    sources = _items(flow)[7].recorded
    assert "Citation searching added 1 records (its lookups could not be read)." in sources


def test_a_backslash_before_a_pipe_cannot_split_a_cell() -> None:
    item = ChecklistItem(
        number=1, section="Title", topic="Title", status="partly", recorded="a\\|b", where=()
    )
    checklist = Checklist(name="PRISMA-ScR", review_type="scoping", items=(item,))
    (row,) = [line for line in checklist_md(checklist).splitlines() if line.startswith("| 1 |")]
    assert "a\\\\\\|b" in row and row.count(" | ") == 5


def test_a_merged_plan_with_no_file_and_no_runs_is_not_called_unsearched(tmp_path: Path) -> None:
    flow = _searched(tmp_path, snowball=False)
    searches = tmp_path / "demo" / "searches"
    for path in searches.glob("full-*.json"):
        path.unlink()
    (searches / "plan.v001.yaml").unlink()
    items = _items(flow)
    lost = "Query plan v1's results were merged, but its file and runs could not be read."
    assert items[7].status == "partly" and lost in items[7].recorded
    assert (items[8].status, items[8].recorded) == ("partly", lost)
    assert items[8].where == ("search_strategy.md", "search_strategy.csv")
    assert "query plan v1 file is missing" in items[20].recorded


def test_an_unreadable_lookup_run_is_a_limitation(tmp_path: Path) -> None:
    flow = _searched(tmp_path)
    draft = draft_from_yaml(flow.store.read_version("snowball", 1))
    (tmp_path / "demo" / "searches" / f"{draft.lookups[0]}.json").unlink()
    assert "1 lookup run(s) of snowball v1 could not be read" in _items(flow)[20].recorded


def test_missing_full_texts_and_unchecked_decisions_are_limitations(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)  # p-a and p-c by the agent alone; p-a and p-b included, neither has pages
    limits = _items(flow)[20].recorded
    assert "2 included papers have no full text" in limits
    assert "2 papers were screened by the agent with no person's check" in limits


def test_nothing_merged_yet_is_said_as_such(tmp_path: Path) -> None:
    items = _items(ProjectFlow.create(tmp_path, "new", "New review", "scoping"))
    assert items[7].recorded == (
        "Not recorded by the project: no search results have been approved and merged, and no "
        "paper was uploaded."
    )
    assert items[8].recorded == (
        "Not recorded by the project: no search results have been approved and merged yet."
    )


def test_a_lost_plan_beside_one_that_ran_is_named_in_both_items(tmp_path: Path) -> None:
    from literate.export.checklist import _facts, _search, _sources

    flow = _searched(tmp_path, snowball=False)
    facts = _facts(flow.store)
    (ran,) = facts.strategy.plans
    lost = ran.model_copy(
        update={"plan_version": 2, "plan_missing": "no query_plan version 2", "searches": ()}
    )
    both = facts.model_copy(
        update={"strategy": facts.strategy.model_copy(update={"plans": (ran, lost)})}
    )
    sentence = "Query plan v2's results were merged, but its file and runs could not be read."
    for status, text, _ in (_sources(both), _search(both)):
        assert status == "partly" and sentence in text
    assert "(2 ran)" in _search(both)[1]


def test_a_skipped_calibration_is_reported(tmp_path: Path) -> None:
    from literate.core.calibration import CALIBRATION_SKIPPED
    from literate.core.models import Event

    flow = _flow(tmp_path)
    flow.store.append(
        "events",
        Event(
            kind=CALIBRATION_SKIPPED,
            stage="filter",
            by=PERSON,
            data={"protocol_version": 1, "skipped": True},
        ),
    )
    _screened(flow)
    nine = _items(flow)[9]
    assert f"Calibration was skipped by {PERSON}: the agent screened without being measured" in (
        nine.recorded
    )
    assert "Calibration on" not in nine.recorded and "Calibration sample" not in nine.recorded
