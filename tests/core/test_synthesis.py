"""The synthesis document, its citation checks and the report (issue H4-3a)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from literate.core.flow import ProjectFlow
from literate.core.models import PaperRecord
from literate.core.synthesis import (
    SynthesisError,
    _reference,
    cited_papers,
    render_report,
    synthesis_from_output,
)
from literate.export.citations import citation_keys, papers_to_bibtex
from tests.stages.test_review import HUMAN, PROTOCOL, _to_review

INCLUDED = {"p-long", "p-two"}


def _output(**changes: Any) -> dict[str, Any]:
    questions = {
        "Q1": {
            "question_id": "Q1",
            "summary": "Both papers use LongBench.",
            "themes": [
                {
                    "name": "Shared benchmark",
                    "description": "LongBench dominates.",
                    "papers": ["p-long", "p-two"],
                }
            ],
            "gaps": ["No benchmark beyond 128k tokens."],
            "contradictions": [
                {
                    "description": "They disagree on the effect of length.",
                    "papers": ["p-two", "p-long"],
                }
            ],
        },
        "Q2": {"question_id": "Q2", "summary": "Code is released."},
        "Q3": {"question_id": "Q3", "summary": "Mostly QA."},
    }
    questions.update(changes)
    return {"overview": "Two papers, one benchmark.", "questions": list(questions.values())}


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``review`` with people's answers for both included papers."""
    flow = ProjectFlow.create(tmp_path, "synth", "Synthesis demo", "scoping")
    _to_review(flow, start=False, blank=False)
    flow.store.write_paper(
        PaperRecord(
            id="p-long",
            title="LongBench",
            authors=["Bai, Yushi", "Lv, Xin"],
            year=2024,
            venue="ACL",
            doi="10.18653/v1/2024.acl-long.172",
            source="upload",
        )
    )
    flow.answer(
        [
            ("p-long", "Q1", True, "LongBench", "We introduce LongBench, a benchmark", 1),
            ("p-long", "Q2", True, "yes", "All code and data are released", 2),
            ("p-long", "Q3", False, "", None, None),
            ("p-two", "Q1", True, "LongBench", "We introduce LongBench", 1),
            ("p-two", "Q2", False, "", None, None),
            ("p-two", "Q3", True, "QA", "Results are discussed at length.", 3),
        ],
        by=HUMAN,
    )
    return flow


def test_the_output_is_checked_and_ordered() -> None:
    output = _output()
    output["questions"].reverse()
    synthesis = synthesis_from_output(output, PROTOCOL, INCLUDED)
    assert [q.question_id for q in synthesis.questions] == ["Q1", "Q2", "Q3"]
    assert synthesis.cited() == ["p-long", "p-two"]


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ({**_output(), "questions": _output()["questions"][:2]}, "not synthesised: Q3"),
        (
            {
                **_output(),
                "questions": [*_output()["questions"], {"question_id": "Q9", "summary": "x"}],
            },
            "not in the protocol: Q9",
        ),
        (
            {
                **_output(),
                "questions": [*_output()["questions"], {"question_id": "Q2", "summary": "x"}],
            },
            "synthesised more than once: Q2",
        ),
        (
            _output(
                Q2={
                    "question_id": "Q2",
                    "summary": "x",
                    "themes": [{"name": "n", "description": "d", "papers": ["p-out"]}],
                }
            ),
            "not included: p-out",
        ),
        (
            _output(
                Q2={
                    "question_id": "Q2",
                    "summary": "x",
                    "themes": [{"name": "n", "description": "d", "papers": []}],
                }
            ),
            "invalid synthesis output",
        ),
        (
            _output(
                Q2={
                    "question_id": "Q2",
                    "summary": "x",
                    "contradictions": [{"description": "d", "papers": ["p-long"]}],
                }
            ),
            "invalid synthesis output",
        ),
        (_output(Q2={"question_id": "Q2", "summary": "   "}), "invalid synthesis output"),
        ({"questions": []}, "invalid synthesis output"),
    ],
)
def test_bad_syntheses_are_refused(output: Any, message: str) -> None:
    with pytest.raises(SynthesisError, match=message):
        synthesis_from_output(output, PROTOCOL, INCLUDED)


def test_the_report(flow: ProjectFlow) -> None:
    synthesis = synthesis_from_output(_output(), PROTOCOL, INCLUDED)
    report = render_report(synthesis, flow.store, PROTOCOL)
    keys = citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])
    long, two = keys["p-long"], keys["p-two"]
    assert report.startswith("# Synthesis demo: literature review report\n")
    assert "**Review question.** How are LLMs evaluated on long documents?" in report
    assert (
        "Records identified: 0 from databases, 0 uploaded, 0 from citation searching; 0 duplicates "
        "removed, 0 records after duplicates removed. Papers screened: 4. Papers included: 2."
        in report
    )
    assert "## Q1. Which benchmark is used?" in report
    assert f"- **Shared benchmark**: LongBench dominates. [{long}; {two}]" in report
    assert "### Gaps\n\n- No benchmark beyond 128k tokens." in report
    assert f"- They disagree on the effect of length. [{two}; {long}]" in report
    assert "## Q2. Is the code released?\n\nCode is released.\n\n## Q3" in report  # no empty lists
    assert f"### [{long}] LongBench" in report
    assert (
        '- Q1: LongBench (p. 1: "We introduce LongBench, a benchmark"; quote check: exact; person)'
        in report
    )
    assert "- Q3: not reported (person)" in report
    assert (
        f"- [{long}] Bai, Yushi; Lv, Xin (2024). LongBench. ACL. doi:10.18653/v1/2024.acl-long.172"
        in report
    )
    assert f"- [{two}] Anonymous (n.d.). A second benchmark." in report
    assert render_report(synthesis, flow.store, PROTOCOL) == report  # deterministic


def test_paper_ids_in_the_prose_become_citations(flow: ProjectFlow) -> None:
    output = {
        "overview": "Two papers (p-long, p-two); p-out was excluded and p-long2 is no paper.",
        "questions": [
            {
                "question_id": "Q1",
                "summary": "LongBench (p-long) and a second one (p-two).",
                "gaps": ["Nothing past 128k tokens, as p-two notes."],
            },
            {"question_id": "Q2", "summary": "Code is released (p-long)."},
            {"question_id": "Q3", "summary": "Mostly QA."},
        ],
    }
    synthesis = synthesis_from_output(output, PROTOCOL, INCLUDED)
    assert synthesis.cited() == []  # no theme or contradiction cites anything
    report = render_report(synthesis, flow.store, PROTOCOL)
    keys = citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])
    long, two = keys["p-long"], keys["p-two"]
    assert f"Two papers [{long}; {two}]; p-out was excluded and p-long2 is no paper." in report
    assert f"LongBench [{long}] and a second one [{two}]." in report
    assert f"- Nothing past 128k tokens, as [{two}] notes." in report
    assert f"Code is released [{long}]." in report
    evidence, references = report.split("## Evidence", 1)[1].split("## References", 1)
    assert f"### [{long}] LongBench" in evidence and f"### [{two}] A second benchmark" in evidence
    assert f"- [{long}] " in references and f"- [{two}] " in references
    assert "p-out" not in references


def test_ids_in_theme_and_contradiction_text_are_cited_too(flow: ProjectFlow) -> None:
    q1 = {
        "question_id": "Q1",
        "summary": "One benchmark.",
        "themes": [{"name": "Shared", "description": "As p-two says.", "papers": ["p-long"]}],
        "contradictions": [{"description": "p-long vs p-two.", "papers": ["p-long", "p-two"]}],
    }
    synthesis = synthesis_from_output(_output(Q1=q1), PROTOCOL, INCLUDED)
    report = render_report(synthesis, flow.store, PROTOCOL)
    keys = citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])
    long, two = keys["p-long"], keys["p-two"]
    assert f"- **Shared**: As [{two}] says. [{long}]" in report
    assert f"- [{long}] vs [{two}]. [{long}; {two}]" in report


def test_bracketed_ids_and_a_stray_bracket(flow: ProjectFlow) -> None:
    output = {
        "overview": "See [p-long, p-two] and [p-two]; a stray [sic then p-long; p-two(2024). "
        "(p-long)(2023)",
        "questions": [{"question_id": q, "summary": "x"} for q in ("Q1", "Q2", "Q3")],
    }
    synthesis = synthesis_from_output(output, PROTOCOL, INCLUDED)
    report = render_report(synthesis, flow.store, PROTOCOL)
    keys = citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])
    long, two = keys["p-long"], keys["p-two"]
    assert (
        f"See [{long}; {two}] and [{two}]; a stray [sic then [{long}]; [{two}] (2024). "
        f"[{long}] (2023)" in report
    )  # "[K](2024)" would render as a link, so a space keeps it text
    assert cited_papers(synthesis, ["p-long", "p-two"]) == ["p-long", "p-two"]


def test_research_question_answers_cite_papers(flow: ProjectFlow) -> None:
    from tests.core.test_gap_questions import RQ_PROTOCOL, _synthesis

    answer = {"research_question_id": "RQ1", "answer": "LongBench, released (p-long, p-two)."}
    output = _synthesis(
        research_questions=[answer, {"research_question_id": "RQ2", "answer": "Long inputs."}]
    )
    output["questions"][0]["themes"] = []  # no theme cites anything
    synthesis = synthesis_from_output(output, RQ_PROTOCOL, INCLUDED)
    assert synthesis.cited() == []
    report = render_report(synthesis, flow.store, RQ_PROTOCOL)
    keys = citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])
    long, two = keys["p-long"], keys["p-two"]
    assert f"## RQ1. Which benchmarks are used?\n\nLongBench, released [{long}; {two}]." in report
    evidence = report.split("## Evidence", 1)[1]
    assert f"### [{long}] LongBench" in evidence and f"### [{two}] A second benchmark" in evidence


def test_keys_match_the_bibtex_export(flow: ProjectFlow) -> None:
    papers = [flow.store.read_paper(p) for p in flow.store.list_papers()]
    bib_keys = re.findall(r"^@\w+\{([^,]+),", papers_to_bibtex(papers), flags=re.M)
    assert list(citation_keys(papers).values()) == bib_keys


def test_paper_text_cannot_open_a_heading(flow: ProjectFlow) -> None:
    flow.store.write_paper(PaperRecord(id="p-two", title="# Injected heading", source="upload"))
    synthesis = synthesis_from_output(
        _output(Q2={"question_id": "Q2", "summary": "## also not a heading\nsecond line"}),
        PROTOCOL,
        INCLUDED,
    )
    report = render_report(synthesis, flow.store, PROTOCOL)
    assert "\n# Injected" not in report and "\\# Injected heading" in report
    assert "\n## also" not in report and "\\## also not a heading second line" in report


# ---- PR #98 round 1 ------------------------------------------------------------------------------


def test_html_and_list_markers_stay_plain_text(flow: ProjectFlow) -> None:
    flow.store.write_paper(
        PaperRecord(
            id="p-two",
            title="<h2>Injected</h2> & more",
            authors=["<b>Bold</b>"],
            venue="<h1>v</h1>",
            source="upload",
        )
    )
    synthesis = synthesis_from_output(
        _output(
            Q2={"question_id": "Q2", "summary": "<h1>Injected</h1>"},
            Q3={"question_id": "Q3", "summary": "1. not a list", "gaps": ["2) nor this"]},
        ),
        PROTOCOL,
        INCLUDED,
    )
    report = render_report(synthesis, flow.store, PROTOCOL)
    assert "<h1>" not in report and "<h2>" not in report and "<b>" not in report
    assert "&lt;h1&gt;Injected&lt;/h1&gt;" in report
    assert "&lt;h2&gt;Injected&lt;/h2&gt; &amp; more" in report
    assert "\n1\\. not a list" in report and "- 2\\) nor this" in report


def test_a_cited_paper_without_an_answer_lists_every_question(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "bare", "Bare", "scoping")
    _to_review(flow, start=False, blank=False)
    flow.answer([("p-two", "Q1", True, "LongBench", "We introduce LongBench", 1)], by=HUMAN)
    synthesis = synthesis_from_output(_output(), PROTOCOL, INCLUDED)
    report = render_report(synthesis, flow.store, PROTOCOL)
    evidence = report.split("## Evidence", 1)[1].split("## References", 1)[0]
    assert evidence.count("- Q1:") == 2 and evidence.count("- Q2: no answer") == 2
    assert evidence.count("- Q3: no answer") == 2


def test_colliding_keys_match_the_bibtex_export(flow: ProjectFlow) -> None:
    from literate.export.citations import citation_key

    twins = [
        PaperRecord(id="p-a_b", title="Same title", authors=["Lee, A"], year=2024, source="upload"),
        PaperRecord(id="p-ab", title="Same title", authors=["Lee, A"], year=2024, source="upload"),
    ]
    assert citation_key(twins[0]) == citation_key(twins[1])  # the suffix path is exercised
    for paper in twins:
        flow.store.write_paper(paper)
    papers = [flow.store.read_paper(p) for p in flow.store.list_papers()]
    bib_keys = re.findall(r"^@\w+\{([^,]+),", papers_to_bibtex(papers), flags=re.M)
    keys = citation_keys(papers)
    assert list(keys.values()) == bib_keys
    assert keys["p-ab"] == keys["p-a_b"] + "a"  # the later one in store order gets the letter


@pytest.mark.parametrize(
    ("title", "venue", "written"),
    [
        ("Long inputs", "ACL", "Long inputs. ACL."),
        ("Long inputs. ", "Proc. ACL.", "Long inputs. Proc. ACL."),
        ("Do LLMs read?", None, "Do LLMs read?"),
        ("Read this!", "ACL", "Read this! ACL."),
    ],
)
def test_a_reference_adds_no_second_full_stop(title: str, venue: str | None, written: str) -> None:
    paper = PaperRecord(id="p", title=title, venue=venue, source="upload")
    assert _reference(paper) == f"Anonymous (n.d.). {written}"
