"""Every place that shows a count agrees with ``prisma.json`` (issue #461, H9-2; SPEC §2 rule 3).

One systematic and one scoping project are built from records written directly. Each place a
researcher can read a count is turned into a small dict of numbers (:func:`_systematic_places`,
:func:`_scoping_places`) and compared, key by key, with the same numbers read from ``prisma.json``.
A place that starts counting differently fails its own row of the parametrised test.
"""

from __future__ import annotations

import csv
import json
import re
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from literate.api.context import ApiContext
from literate.api.fulltext import state as fulltext_state
from literate.core.flow import PAPERS_MERGED, ProjectFlow
from literate.core.fulltext import fulltext_counts
from literate.core.models import Decision, Event, PaperRecord, Retrieval, SearchRun, Study
from literate.core.prisma import reported_identification
from literate.core.protocol import Criterion, Protocol, Question
from literate.core.synthesis import QuestionSynthesis, Synthesis, render_report
from literate.export.checklist import prisma_scr_checklist
from literate.export.fulltext import FULLTEXT_EXCLUDED
from literate.export.methods import METHODS_MD
from literate.export.prisma2020 import prisma_2020_checklist
from literate.export.report import PRISMA_DIAGRAM, PRISMA_JSON, export_all
from literate.export.strategy import STRATEGY_CSV, STRATEGY_MD
from tests.stages.test_filter import HUMAN, _to_filter

PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(Question(id="Q1", text="Which benchmark?"),),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    exclusion=(Criterion(id="E1", text="Not in English"), Criterion(id="E2", text="No data")),
)
PAPERS = (
    *(PaperRecord(id=f"d-{n}", title=f"Imported {n}", found_via="import:imp-1") for n in range(5)),
    *(PaperRecord(id=f"u-{n}", title=f"Uploaded {n}", found_via="upload") for n in range(3)),
)
SYNTHESIS = Synthesis(
    overview="An overview.", questions=(QuestionSynthesis(question_id="Q1", summary="A summary."),)
)
Numbers = dict[str, Any]


def _decide(
    flow: ProjectFlow, paper: str, stage: str, decision: str, criterion: str = "I1", by: str = HUMAN
) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id=paper,
            stage=stage,
            decision=decision,  # type: ignore[arg-type]
            criterion=criterion,
            reason="fixture",
            confidence=1.0,
            by=by,
            protocol_version=1,
        ),
    )


def _project(tmp_path: Path, slug: str, review_type: str) -> ProjectFlow:
    """Three uploads, then a Scopus export of seven records: five new, one that matched the
    earlier upload ``u-0`` and one duplicate of ``d-0``. ``d-4`` is excluded at title/abstract."""
    flow = ProjectFlow.create(tmp_path, slug, "Counts", review_type)
    _to_filter(flow, PROTOCOL, start=False, papers=PAPERS)
    store = flow.store
    for n in range(3):
        store.append("events", Event(kind="ingest.done", data={"paper_id": f"u-{n}"}))
    run = SearchRun(
        run_id="imp-1",
        database="Scopus",
        query="llm",
        kind="import",
        source_type="database",
        records_in_file=7,
    )
    store.write_search_run(run)
    merged = {
        "import_run_id": "imp-1",
        "identified": 7,
        "duplicates": 2,
        "added": 5,
        "merges": [["r-u", "u-0"], ["r-d", "d-0"]],
    }
    store.append("events", Event(kind=PAPERS_MERGED, data=merged))
    for paper in store.list_papers():
        if paper == "d-4":
            _decide(flow, paper, "filter", "exclude", "E1")
        else:
            _decide(flow, paper, "filter", "unsure" if paper == "u-0" else "include")
    return flow


@pytest.fixture(scope="module")
def systematic(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, ProjectFlow]:
    """Study S1 links ``d-0`` (a person included it), ``d-1`` (only the agent excluded it) and
    ``d-2`` (a person excluded it, E1); ``d-3`` was not retrieved; ``u-0`` is excluded for E2,
    ``u-1`` included and ``u-2`` not assessed yet."""
    root = tmp_path_factory.mktemp("systematic")
    flow = _project(root, "sr", "systematic")
    full = "filter.fulltext"
    _decide(flow, "d-0", full, "include")
    _decide(flow, "d-1", full, "exclude", "E2", by="fulltext-agent")
    _decide(flow, "d-2", full, "exclude", "E1")
    _decide(flow, "u-0", full, "exclude", "E2")
    _decide(flow, "u-1", full, "include")
    study = Study(study_id="S1", report_ids=["d-0", "d-1", "d-2"], primary_report="d-0", by=HUMAN)
    flow.store.append("studies", study)
    gone = Retrieval(paper_id="d-3", status="not_retrieved", reason="no copy", by=HUMAN)
    flow.store.append("retrievals", gone)
    export_all(flow.store)
    return root, flow


@pytest.fixture(scope="module")
def scoping(tmp_path_factory: pytest.TempPathFactory) -> ProjectFlow:
    flow = _project(tmp_path_factory.mktemp("scoping"), "sc", "scoping")
    export_all(flow.store)
    return flow


def _int(pattern: str, text: str) -> int:
    found = re.findall(pattern, text)
    assert len(found) == 1, f"{pattern!r} found {len(found)} times"
    return int(found[0])


def _sum(pattern: str, text: str) -> int:
    found = re.findall(pattern, text)
    assert found, f"{pattern!r} not found"
    return sum(int(n) for n in found)


def _reasons(text: str) -> dict[str, int]:
    """``E1 1, E2 1`` or ``E1: 1<br/>E2: 1`` as counts by reason, added up over both columns."""
    out: dict[str, int] = {}
    for reason, n in re.findall(r"(E\d+|I\d+|other):? (\d+)", text):
        out[reason] = out.get(reason, 0) + int(n)
    return out


def _texts(flow: ProjectFlow) -> dict[str, Numbers]:
    """Uploads and duplicates removed as the report, ``methods.md`` and the appendix give them."""
    store = flow.store
    report = render_report(SYNTHESIS, store, PROTOCOL)
    methods = store.read_report_artifact(METHODS_MD)
    strategy = store.read_report_artifact(STRATEGY_MD)
    (upload_row,) = [
        r
        for r in csv.DictReader(store.read_report_artifact(STRATEGY_CSV).splitlines())
        if "upload" in r.values()
    ]
    in_csv = [int(v) for v in upload_row.values() if v.isdigit()]
    assert in_csv == [_int(r"Papers uploaded by hand: (\d+)\.", strategy)]
    return {
        "report.md Methods": {
            "uploaded": _int(r"(\d+) uploaded,", report),
            "duplicates": _int(r"(\d+) duplicates removed,", report),
        },
        "methods.md": {
            "uploaded": _int(r"Papers uploaded directly: \[(\d+)\]", methods),
            "duplicates": _int(r"Duplicates removed when merging searches: \[(\d+)\]", methods),
        },
        "search_strategy.md": {
            "uploaded": _int(r"\| Uploaded by hand \| (\d+) \|", strategy),
            "duplicates": _int(r"\| Duplicates removed \| (\d+) \|", strategy),
        },
        "search_strategy.csv": {"uploaded": in_csv[0]},
    }


def _systematic_reference(flow: ProjectFlow) -> Numbers:
    data = json.loads(flow.store.read_report_artifact(PRISMA_JSON))
    cols = [data["databases_and_registers"], data["other_methods"]]
    excluded: dict[str, int] = {}
    for col in cols:
        for reason, n in col["reports_excluded_by_reason"].items():
            excluded[reason] = excluded.get(reason, 0) + n
    return {
        "uploaded": data["records_uploaded"],
        "duplicates": data["duplicates_removed"],
        "screened": sum(c["records_screened"] for c in cols),
        "sought": sum(c["reports_sought"] for c in cols),
        "not_retrieved": sum(c["reports_not_retrieved"] for c in cols),
        "assessed": sum(c["reports_assessed"] for c in cols),
        "undecided": sum(c["awaiting_assessment"] for c in cols),
        "excluded": excluded,
        "included_reports": data["reports_of_included_studies"],
        "included_studies": data["studies_included"],
    }


def _fulltext(counts: dict[str, Any]) -> Numbers:
    keys = (
        "sought",
        "not_retrieved",
        "assessed",
        "undecided",
        "excluded",
        "included_reports",
        "included_studies",
    )
    return {k: counts[k] for k in keys}


def _systematic_places(root: Path, flow: ProjectFlow) -> dict[str, Numbers]:
    store = flow.store
    diagram = store.read_report_artifact(PRISMA_DIAGRAM)
    # the route's own function over this folder store (the server runs it over Postgres)
    unlocked: Any = lambda slug: nullcontext()  # noqa: E731
    ctx = ApiContext(root, unlocked, unlocked, runtime_for=None, projects=None)  # type: ignore[arg-type]
    api = fulltext_state(ctx, "sr")
    rows = list(csv.DictReader(store.read_report_artifact(FULLTEXT_EXCLUDED).splitlines()))
    by_reason: dict[str, int] = {}
    for row in rows:
        by_reason[row["reason_id"]] = by_reason.get(row["reason_id"], 0) + 1
    items = {i.item: i.recorded for i in prisma_2020_checklist(store).items}
    return {
        "prisma.md": {
            "uploaded": _int(r"Uploads \(n = (\d+)\)", diagram),
            "duplicates": _int(r"Duplicate records removed \(n = (\d+)\)", diagram),
            "screened": _sum(r"Records screened \(n = (\d+)\)", diagram),
            "sought": _sum(r"Reports sought for retrieval \(n = (\d+)\)", diagram),
            "not_retrieved": _sum(r"Reports not retrieved \(n = (\d+)\)", diagram),
            "assessed": _sum(r"Reports assessed for eligibility \(n = (\d+)\)", diagram),
            "undecided": _sum(r"Awaiting assessment \(n = (\d+)\)", diagram),
            "excluded": _reasons(" ".join(re.findall(r'_rx\["(.*)"\]', diagram))),
            "included_reports": _int(r"Reports of included studies \(n = (\d+)\)", diagram),
            "included_studies": _int(r"Studies included in review \(n = (\d+)\)", diagram),
        },
        "fulltext_counts": _fulltext(fulltext_counts(store).model_dump()),
        "GET fulltext": _fulltext(api["counts"]),
        "fulltext_excluded.csv": {"excluded": by_reason},
        **_texts(flow),
        "checklist item 6": {"uploaded": _int(r"matched no search: (\d+)\.", items["6"])},
        "checklist item 16a": {
            "screened": _int(r"Records screened: (\d+);", items["16a"]),
            "assessed": _int(r"reports assessed: (\d+);", items["16a"]),
            "not_retrieved": _int(r"not retrieved: (\d+);", items["16a"]),
            "included_studies": _int(r"studies included: (\d+) in", items["16a"]),
            "included_reports": _int(r"in (\d+) reports\.", items["16a"]),
            "undecided": _int(r"(\d+) still to screen\.", items["16a"]),
        },
        "checklist item 16b": {"excluded": _reasons(items["16b"])},
    }


SYSTEMATIC_PLACES = (
    "prisma.md",
    "fulltext_counts",
    "GET fulltext",
    "fulltext_excluded.csv",
    "report.md Methods",
    "methods.md",
    "search_strategy.md",
    "search_strategy.csv",
    "checklist item 6",
    "checklist item 16a",
    "checklist item 16b",
)


def test_the_systematic_fixture_counts_what_it_was_built_to(
    systematic: tuple[Path, ProjectFlow],
) -> None:
    root, flow = systematic
    assert _systematic_reference(flow) == {
        "uploaded": 2,  # u-1 and u-2: the import matched u-0, which counts in its column (#441)
        "duplicates": 1,  # the duplicate of d-0; the record that matched u-0 is not one
        "screened": 8,
        "sought": 7,
        "not_retrieved": 1,
        "assessed": 5,
        "undecided": 1,
        "excluded": {"E1": 1, "E2": 1},  # d-2 by a person, though linked; u-0
        "included_reports": 3,  # d-0, u-1, and d-1: only the agent excluded it (#439)
        "included_studies": 2,
    }
    assert set(_systematic_places(root, flow)) == set(SYSTEMATIC_PLACES)


@pytest.mark.parametrize("place", SYSTEMATIC_PLACES)
def test_a_systematic_review_counts_the_same_everywhere(
    systematic: tuple[Path, ProjectFlow], place: str
) -> None:
    root, flow = systematic
    reference = _systematic_reference(flow)
    shown = _systematic_places(root, flow)[place]
    assert shown and shown == {key: reference[key] for key in shown}, place


def _scoping_reference(flow: ProjectFlow) -> Numbers:
    data = json.loads(flow.store.read_report_artifact(PRISMA_JSON))
    ident, screen = data["identification"], data["screening"]
    return {
        "databases": ident["records_from_databases"],
        "uploaded": ident["records_from_uploads"],
        "duplicates": ident["duplicates_removed"],
        "screened": screen["screened"],
        "excluded": screen["excluded"],
        "unsure": screen["unsure"],
        "included": data["inclusion"]["included"],
    }


def _scoping_places(flow: ProjectFlow) -> dict[str, Numbers]:
    store = flow.store
    diagram = store.read_report_artifact(PRISMA_DIAGRAM)
    report = render_report(SYNTHESIS, store, PROTOCOL)
    (item,) = [
        i.recorded
        for i in prisma_scr_checklist(store).items
        if "duplicates removed: " in i.recorded
    ]
    texts = _texts(flow)
    texts["report.md Methods"] |= {
        "databases": _int(r"(\d+) from databases,", report),
        "screened": _int(r"Papers screened: (\d+)\.", report),
        "included": _int(r"Papers included: (\d+)\.", report),
    }
    return {
        "prisma.md": {
            "databases": _int(r"Records from databases \(n = (\d+)\)", diagram),
            "uploaded": _int(r"Records uploaded \(n = (\d+)\)", diagram),
            "duplicates": _int(r"Duplicates removed \(n = (\d+)\)", diagram),
            "screened": _int(r"Records screened \(n = (\d+)\)", diagram),
            "excluded": _int(r"Records excluded \(n = (\d+)\)", diagram),
            "unsure": _int(r"Unsure \(n = (\d+)\)", diagram),
            "included": _int(r"Studies included \(n = (\d+)\)", diagram),
        },
        **texts,
        "checklist": {
            "databases": _int(r"Records from databases: (\d+);", item),
            "uploaded": _int(r"uploaded: (\d+);", item),
            "duplicates": _int(r"duplicates removed: (\d+)\.", item),
            "screened": _int(r"Screened: (\d+);", item),
            "excluded": _int(r"excluded: (\d+)", item),
            "unsure": _int(r"unsure: (\d+);", item),
            "included": _int(r"included: (\d+)\.", item),
        },
    }


SCOPING_PLACES = (
    "prisma.md",
    "report.md Methods",
    "methods.md",
    "search_strategy.md",
    "search_strategy.csv",
    "checklist",
)


def test_a_scoping_review_reports_what_it_did_before(scoping: ProjectFlow) -> None:
    """The one-phase flow keeps ``identification()``'s numbers: every upload and every duplicate."""
    assert _scoping_reference(scoping) == {
        "databases": 7,
        "uploaded": 3,
        "duplicates": 2,
        "screened": 8,
        "excluded": 1,
        "unsure": 1,
        "included": 6,
    }
    assert set(_scoping_places(scoping)) == set(SCOPING_PLACES)


@pytest.mark.parametrize("place", SCOPING_PLACES)
def test_a_scoping_review_counts_the_same_everywhere(scoping: ProjectFlow, place: str) -> None:
    reference = _scoping_reference(scoping)
    shown = _scoping_places(scoping)[place]
    assert shown and shown == {key: reference[key] for key in shown}, place


def test_the_reported_identification_still_adds_up(
    systematic: tuple[Path, ProjectFlow], scoping: ProjectFlow
) -> None:
    """Databases + uploads - duplicates = records left, after the PRISMA 2020 numbers replace
    identification()'s (review of #465, R1-2)."""
    for flow in (systematic[1], scoping):
        ident = reported_identification(flow.store)
        assert ident.records_after_duplicates_removed == (
            ident.records_from_databases + ident.records_from_uploads - ident.duplicates_removed
        ), flow.store.slug
