"""The screening record and the charting table (issue H4-6)."""

from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.models import Answer, Decision, PaperRecord
from literate.core.protocol import Criterion, Protocol, Question, protocol_to_yaml
from literate.export.citations import citation_keys
from literate.export.report import export_all
from literate.export.tables import (
    CHARTING_FIXED,
    SCREENING_COLUMNS,
    charting_csv,
    screening_csv,
)

HUMAN = "dana"
PROTOCOL = Protocol.model_validate(
    {
        "review_question": "How are LLMs evaluated on long documents?",
        "research_questions": [{"id": "RQ1", "text": "Which benchmarks are used?"}],
        "questions": [
            {"id": "Q1", "text": "Which benchmark is used?", "serves": ["RQ1"]},
            {"id": "Q2", "text": "Is the code released?", "answer_type": "yes_no"},
            {"id": "Q3", "text": "What is left untested?", "kind": "gap", "serves": ["RQ1"]},
        ],
        "inclusion": [
            {"id": "I1", "text": "Evaluates an LLM"},
            {"id": "I2", "text": "Uses long documents"},
        ],
        "exclusion": [{"id": "E1", "text": "Not in English"}],
    }
)
PAPERS = (
    PaperRecord(id="p-a", title="LongBench", source="upload", year=2024),
    PaperRecord(id="p-b", title="=HYPERLINK(evil)", source="arxiv", found_via="search"),
    PaperRecord(id="p-c", title="Excluded", source="upload"),
    PaperRecord(id="p-d", title="Not screened", source="upload"),
)


def _flow(tmp_path: Path, protocol: Protocol | None = PROTOCOL) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    if protocol is not None:
        flow.start_drafting("scoping", by="scoping-agent")
        flow.store.write_version("protocol", protocol_to_yaml(protocol))
        flow.submit("scoping", by="scoping-agent")
        flow.approve("scoping", by=HUMAN)
    for paper in PAPERS:
        flow.store.write_paper(paper)
    return flow


def _decide(flow: ProjectFlow, paper: str, decision: str, criterion: str, by: str) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id=paper,
            stage="filter",
            decision=decision,  # type: ignore[arg-type]
            criterion=criterion,
            reason=f"{decision} by {by}",
            confidence=1.0 if by == HUMAN else 0.8,
            by=by,
            protocol_version=1,
        ),
    )


def _answer(flow: ProjectFlow, paper: str, question: str, by: str, **kw: object) -> None:
    found = kw.pop("found", True)
    fields: dict[str, object] = {"answer": "not reported", "found": False}
    if found:
        fields = {"answer": "LongBench", "found": True, "quote": "We introduce", "page": 1}
        fields["quote_check"] = "exact"
    fields.update(kw)
    flow.store.append(
        "answers",
        Answer.model_validate(
            {"paper_id": paper, "question_id": question, "by": by, "protocol_version": 1, **fields}
        ),
    )


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(StringIO(text)))


def _screened(flow: ProjectFlow) -> None:
    _decide(flow, "p-a", "include", "I1,I2", "filter-agent")  # an agent include names every one
    _decide(flow, "p-b", "exclude", "E1", "filter-agent")
    _decide(flow, "p-b", "include", "manual", HUMAN)  # a person overturns the agent
    _decide(flow, "p-c", "exclude", "E1", "filter-agent")


def test_screening_lists_every_paper_with_its_final_decision(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)
    header, *rows = _rows(screening_csv(flow.store))
    assert tuple(header) == SCREENING_COLUMNS
    keys = citation_keys(list(PAPERS))
    by_id = {row[0]: dict(zip(header, row, strict=True)) for row in rows}
    assert [row[0] for row in rows] == ["p-a", "p-b", "p-c", "p-d"]  # library order
    a = by_id["p-a"]
    assert (a["citation_key"], a["decision"], a["criterion"], a["criterion_text"]) == (
        keys["p-a"],
        "include",
        "I1,I2",
        "Evaluates an LLM; Uses long documents",
    )
    assert (a["decided_by"], a["decided_as"], a["confidence"], a["year"]) == (
        "filter-agent",
        "agent",
        "0.8",
        "2024",
    )
    b = by_id["p-b"]
    assert (b["decision"], b["criterion"], b["criterion_text"]) == ("include", "manual", "")
    assert (b["decided_by"], b["decided_as"], b["reason"]) == (HUMAN, "person", "include by dana")
    assert b["title"] == "'=HYPERLINK(evil)"  # escaped for spreadsheets
    assert by_id["p-c"]["criterion_text"] == "Not in English"
    d = by_id["p-d"]
    assert d["title"] == "Not screened" and all(d[c] == "" for c in SCREENING_COLUMNS[6:])


def test_several_and_dropped_criteria_are_spelled_out(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _decide(flow, "p-a", "exclude", "I2,E1", "filter-agent")
    _decide(flow, "p-b", "exclude", "E1, E9", HUMAN)  # E9 was dropped by an amendment
    header, *rows = _rows(screening_csv(flow.store))
    text = {row[0]: dict(zip(header, row, strict=True))["criterion_text"] for row in rows}
    assert text["p-a"] == "Uses long documents; Not in English"
    assert text["p-b"] == "Not in English; [E9: not in the adopted protocol]"


def test_charting_has_two_columns_per_extract_question(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)
    _answer(flow, "p-a", "Q1", "review-agent")
    _answer(flow, "p-a", "Q2", "review-agent", found=False)
    _answer(flow, "p-b", "Q1", "review-agent", quote_check="not_found")
    _answer(flow, "p-b", "Q1", HUMAN, answer="-1 benchmarks", quote="Table 2", page=4)
    header, *rows = _rows(charting_csv(flow.store))
    assert header == [
        *CHARTING_FIXED,
        "Q1: Which benchmark is used?",
        "Q1 evidence",
        "Q2: Is the code released?",
        "Q2 evidence",
    ]  # the gap question Q3 has no column
    assert [row[0] for row in rows] == ["p-a", "p-b"]  # included papers only
    a, b = rows
    assert a[4:] == ["LongBench", 'p. 1: "We introduce" (exact; agent)', "not reported", ""]
    # the person's answer wins; an answer starting with "-" is escaped; Q2 has no answer
    assert b[4:] == ["'-1 benchmarks", 'p. 4: "Table 2" (exact; person)', "", ""]
    assert b[2] == "'=HYPERLINK(evil)"


def test_charting_before_scoping_is_only_the_header(tmp_path: Path) -> None:
    flow = _flow(tmp_path, protocol=None)
    assert _rows(charting_csv(flow.store)) == [list(CHARTING_FIXED)]
    header, *rows = _rows(screening_csv(flow.store))
    assert len(rows) == len(PAPERS) and all(row[6] == "" for row in rows)


def test_export_all_writes_both_tables(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    _screened(flow)
    files, _ = export_all(flow.store)
    assert files[4:6] == ["screening.csv", "charting.csv"]
    assert flow.store.read_report_artifact("screening.csv") == screening_csv(flow.store)
    assert flow.store.read_report_artifact("charting.csv").startswith(
        "id,citation_key,title,year,Q1"
    )


def test_a_protocol_without_research_questions_charts_every_question(tmp_path: Path) -> None:
    plain = Protocol(
        review_question="RQ?",
        questions=(Question(id="Q1", text="Which?"),),
        inclusion=(Criterion(id="I1", text="Fits"),),
    )
    flow = _flow(tmp_path, protocol=plain)
    header, *_ = _rows(charting_csv(flow.store))
    assert header == [*CHARTING_FIXED, "Q1: Which?", "Q1 evidence"]


def test_an_unscreened_criterion_reads_in_words() -> None:
    from literate.core.decisions import UNSCREENED
    from literate.export.tables import _criterion_text

    assert _criterion_text(UNSCREENED, {"I1": "Evaluates an LLM"}) == (
        "the agent could not screen this paper"
    )
    assert _criterion_text("I1", {"I1": "Evaluates an LLM"}) == "Evaluates an LLM"
