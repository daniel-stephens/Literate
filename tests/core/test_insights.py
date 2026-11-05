"""The papers' flow and chart counts, and PRISMA with a plan file missing (issue H5-8)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.core.flow import PAPERS_MERGED, ProjectFlow
from literate.core.insights import insights
from literate.core.models import Answer, Event, PaperRecord
from literate.core.prisma import identification, prisma, render_prisma
from literate.core.protocol import Criterion, Protocol, Question
from literate.export.report import export_all
from tests.core.test_prisma_flow import _agent
from tests.stages.test_filter import HUMAN, _to_filter

PAPERS = (
    PaperRecord(id="p-0", title="A", year=2024, source="upload"),
    PaperRecord(id="p-1", title="B", year=2024, source="pubmed", found_via="search:r1"),
    PaperRecord(id="p-2", title="C", year=2025, source="pubmed", found_via="search:r1"),
    PaperRecord(id="p-3", title="D", source="openalex", found_via="snowball:p-0"),
    PaperRecord(id="p-4", title="E", year=2025, source="upload"),
    PaperRecord(id="p-5", title="F", year=2023, source="upload"),
    PaperRecord(id="p-6", title="G", year=2023, source="upload"),
    PaperRecord(id="p-7", title="H", year=2023, source="upload"),
)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """p-0 kept by both; p-1 agent out; p-2 agent out, person agrees; p-3 agent out, put back;
    p-4 agent kept, person took off; p-5 person alone took off; p-6 agent unsure; p-7 undecided."""
    flow = ProjectFlow.create(tmp_path, "ins", "Insights", "scoping")
    _to_filter(flow, start=False, papers=PAPERS)
    _agent(flow, "p-0", "include", "I1")
    _agent(flow, "p-1", "exclude", "E1")
    _agent(flow, "p-2", "exclude", "I1, E1")
    _agent(flow, "p-3", "exclude", "E1")
    _agent(flow, "p-4", "include", "I1")
    _agent(flow, "p-6", "unsure", "I1")
    flow.confirm(["p-0", "p-2"], by=HUMAN)
    flow.decide(
        [
            ("p-3", "include", "I1", "fits after all"),
            ("p-4", "exclude", "E1", "off topic"),
            ("p-5", "exclude", "manual", "a retraction"),
        ],
        by=HUMAN,
    )
    return flow


def test_the_flow_counts_each_step_and_names_its_papers(flow: ProjectFlow) -> None:
    f = insights(flow.store).flow
    assert f.library.count == 8
    assert f.agent_screened.count == 6
    assert set(f.agent_removed.paper_ids) == {"p-1", "p-2", "p-3"}
    assert f.after_agent.count == 5
    assert set(f.person_removed.paper_ids) == {"p-4", "p-5"}
    assert f.person_restored.paper_ids == ("p-3",)
    assert f.after_person.count == 4
    assert set(f.included.paper_ids) == {"p-0", "p-3"}
    assert f.unsure.paper_ids == ("p-6",)
    assert f.undecided.paper_ids == ("p-7",)


def test_the_flow_always_adds_up(flow: ProjectFlow) -> None:
    f = insights(flow.store).flow
    assert f.after_agent.count == f.library.count - f.agent_removed.count
    assert f.after_person.count == (
        f.after_agent.count - f.person_removed.count + f.person_restored.count
    )
    assert f.after_person.count == f.included.count + f.unsure.count + f.undecided.count
    assert set(f.after_person.paper_ids) == {
        *f.included.paper_ids,
        *f.unsure.paper_ids,
        *f.undecided.paper_ids,
    }


def test_exclusion_reasons_use_the_criterion_text_and_count_most_first(flow: ProjectFlow) -> None:
    result = insights(flow.store)
    reasons = {b.key: b for b in result.exclusion_reasons}
    assert set(reasons["E1"].paper_ids) == {"p-1", "p-2", "p-4"}
    assert reasons["I1"].paper_ids == ("p-2",)  # the space in "I1, E1" does not make a new key
    assert reasons["manual"].label == "Another reason, written by a person"
    assert result.exclusion_reasons[0].key == "E1"
    assert reasons["E1"].label != "E1"


def test_who_decided_keeps_agreement_and_change_apart(flow: ProjectFlow) -> None:
    deciders = {b.key: set(b.paper_ids) for b in insights(flow.store).deciders}
    assert deciders["agent"] == {"p-1", "p-6"}
    assert deciders["agreed"] == {"p-0", "p-2"}
    assert deciders["changed"] == {"p-3", "p-4"}
    assert deciders["person"] == {"p-5"}


def test_years_and_sources(flow: ProjectFlow) -> None:
    result = insights(flow.store)
    assert [y.year for y in result.years] == ["2023", "2024", "2025", "unknown"]
    unknown = result.years[-1]
    assert unknown.library.paper_ids == ("p-3",) and unknown.included.paper_ids == ("p-3",)
    assert result.years[1].library.count == 2 and result.years[1].included.paper_ids == ("p-0",)
    sources = {b.key: b.count for b in result.sources}
    assert sources == {"upload": 5, "search:pubmed": 2, "snowball": 1}
    assert result.sources[0].label == "Uploaded"


def _answers(flow: ProjectFlow, question: str, rows: dict[str, str | None], check: str) -> None:
    for paper, value in rows.items():
        flow.store.append(
            "answers",
            Answer(
                paper_id=paper,
                question_id=question,
                answer=value or "not reported",
                found=value is not None,
                quote="a quote" if value else None,
                page=1 if value else None,
                quote_check=check if value else None,  # type: ignore[arg-type]
                by=HUMAN,
                protocol_version=1,
            ),
        )


def test_category_and_yes_no_questions_are_charted_and_text_ones_are_not(tmp_path: Path) -> None:
    protocol = Protocol(
        review_question="How?",
        questions=(
            Question(id="Q1", text="Which benchmark?"),
            Question(id="Q2", text="Which kind?", answer_type="category", categories=("a", "b")),
            Question(id="Q3", text="Open?", answer_type="yes_no"),
        ),
        inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
        exclusion=(Criterion(id="E1", text="Not in English"),),
    )
    flow = ProjectFlow.create(tmp_path, "ans", "Answers", "scoping")
    _to_filter(flow, protocol, start=False, papers=PAPERS[:3])
    flow.decide([(p.id, "include", "I1", "fits") for p in PAPERS[:2]], by=HUMAN)
    flow.decide([("p-2", "exclude", "E1", "out")], by=HUMAN)
    _answers(flow, "Q2", {"p-0": "a", "p-1": None, "p-2": "b"}, "exact")
    _answers(flow, "Q3", {"p-0": "yes", "p-1": "yes"}, "fuzzy")
    charts = {c.question_id: c for c in insights(flow.store).answers}
    assert set(charts) == {"Q2", "Q3"}  # Q1 is text
    # a listed category nobody chose still shows; the excluded paper's answer does not count
    q2 = {b.key: b.paper_ids for b in charts["Q2"].buckets}
    assert q2 == {"a": ("p-0",), "b": (), "not reported": ("p-1",)}
    assert {b.key: b.count for b in charts["Q3"].buckets} == {"yes": 2, "no": 0}
    assert charts["Q2"].text == "Which kind?" and charts["Q3"].answer_type == "yes_no"


def test_an_empty_project_has_empty_charts(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    result = insights(flow.store)  # no protocol, no papers
    assert result.answers == () and result.exclusion_reasons == () and result.years == ()
    assert result.flow.library.count == 0
    assert all(b.count == 0 for b in result.quote_checks)


def test_quote_checks_count_answers_of_included_papers(flow: ProjectFlow) -> None:
    from literate.core.answers import adopted_questions

    question = adopted_questions(flow.store)[0]
    _answers(flow, question, {"p-0": "x", "p-3": None}, "exact")
    _answers(flow, question, {"p-4": "excluded paper"}, "not_found")
    checks = {b.key: b for b in insights(flow.store).quote_checks}
    assert checks["exact"].count == 1 and checks["exact"].paper_ids == ("p-0",)
    assert checks["not_found"].count == 0  # p-4 is excluded; a not-reported answer has no quote


def _merge_without_plan(flow: ProjectFlow) -> None:
    flow.store.append(
        "events",
        Event(
            kind=PAPERS_MERGED,
            stage="gather.search",
            by=HUMAN,
            data={"plan_version": 1, "added": 7, "duplicates": 2, "identified": 9},
        ),
    )


def test_a_missing_plan_file_is_named_and_counted_from_the_merge(flow: ProjectFlow) -> None:
    _merge_without_plan(flow)
    ident = identification(flow.store)
    assert ident.missing_plans == (1,)
    assert ident.records_from_databases == 9 and ident.duplicates_removed == 2
    assert ident.databases == ()
    counts = prisma(flow.store)
    assert "Search plan file missing for version 1" in render_prisma(counts)
    files, exported = export_all(flow.store)  # the owner's rescued project failed here
    assert "prisma.md" in files and exported.identification.missing_plans == (1,)


def test_a_complete_log_names_no_missing_plan(flow: ProjectFlow) -> None:
    assert identification(flow.store).missing_plans == ()
    assert "missing" not in render_prisma(prisma(flow.store))


def test_the_route_returns_the_counts_and_404s_for_an_unknown_project(
    flow: ProjectFlow, tmp_path: Path
) -> None:
    client = TestClient(create_app(tmp_path), raise_server_exceptions=False)
    body = client.get("/projects/ins/insights").json()
    assert body["flow"]["library"]["count"] == 8
    assert body["flow"]["person_restored"]["paper_ids"] == ["p-3"]
    assert client.get("/projects/nope/insights").status_code == 404
