"""Quote and claim checks in the report (H13-10, #586)."""

# ruff: noqa: F811  (each test takes the imported ``flow`` fixture as its argument)

from __future__ import annotations

from pathlib import Path
from typing import Any

from literate.core.flow import ProjectFlow
from literate.core.models import PageText
from literate.core.report_checks import ReportChecks
from literate.core.synthesis import report_with_checks, synthesis_from_output
from literate.export.citations import citation_keys
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.synthesis import run_synthesis
from tests.core.test_synthesis import INCLUDED, _output, flow  # noqa: F401  (the fixture)
from tests.stages.test_review import HUMAN, PAGES, PROTOCOL

INTRO = (
    "When this report was written, every quote in the evidence below was looked for again in "
    "its paper's text"
)


def _checked(flow: ProjectFlow, output: dict[str, Any] | None = None) -> tuple[str, ReportChecks]:
    synthesis = synthesis_from_output(output or _output(), PROTOCOL, INCLUDED)
    return report_with_checks(synthesis, flow.store, PROTOCOL)


def _keys(flow: ProjectFlow) -> dict[str, str]:
    return citation_keys([flow.store.read_paper(p) for p in flow.store.list_papers()])


def test_quotes_in_their_papers_and_citations_resting_on_them(flow: ProjectFlow) -> None:
    report, checks = _checked(flow)
    assert [(q.paper_id, q.question_id, q.status) for q in checks.quotes] == [
        ("p-long", "Q1", "exact"),
        ("p-long", "Q2", "exact"),
        ("p-two", "Q1", "exact"),
        ("p-two", "Q3", "exact"),
    ]  # not-reported answers have no quote to check
    assert [(c.kind, c.question_id, c.paper_id, c.status) for c in checks.citations] == [
        ("theme", "Q1", "p-long", "supported"),
        ("theme", "Q1", "p-two", "supported"),
        ("contradiction", "Q1", "p-two", "supported"),
        ("contradiction", "Q1", "p-long", "supported"),
    ]
    assert checks.failed_quotes == () and checks.untraced == ()
    section = report[report.index("## Quote and claim checks") : report.index("## Evidence")]
    assert INTRO in section
    assert (
        "- Quotes: 4 checked; 4 found word for word, 0 found with small differences, 0 not "
        "found where cited.\n"
        "- Citations: 4 checked; 4 rest on a quote that was found, 0 do not.\n" in section
    )
    assert "###" not in section  # nothing failed: no list of failures, and it says so
    assert section.rstrip().endswith("0 do not.\n\nNo failures were found.")
    assert {c.scope for c in checks.citations} == {"question"}
    assert report.index("## Quote and claim checks") < report.index("## Evidence")
    assert report.rstrip().rpartition("\n## ")[2].startswith("References")  # still last
    assert _checked(flow)[0] == report  # the same inputs give the same text


def test_a_quote_no_longer_in_the_text_another_page_and_no_text(flow: ProjectFlow) -> None:
    long, two = _keys(flow)["p-long"], _keys(flow)["p-two"]
    # the answers were recorded as exact; the text they are checked against has changed since
    flow.store.write_pages(
        "p-long",
        [
            PageText(page=1, text="A wholly different first page about something else."),
            PageText(page=2, text="Nothing here."),
            PageText(page=3, text="Still nothing."),  # a quote may run on to the next page
            PageText(page=4, text="All code and data are released under an open licence."),
        ],
    )
    report, checks = _checked(flow)
    by = {(q.paper_id, q.question_id): q for q in checks.quotes}
    assert by["p-long", "Q1"].status == "not_found"
    assert (by["p-long", "Q2"].status, by["p-long", "Q2"].found_page) == ("wrong_page", 4)
    assert by["p-two", "Q1"].status == "exact"
    assert len(checks.failed_quotes) == 2
    assert (
        "2 found word for word, 0 found with small differences, 2 not found where cited" in report
    )
    assert (
        "### Quotes not found where cited\n\n"
        f"- [{long}] Q1, p. 1: the quote is not in the paper's text.\n"
        f"- [{long}] Q2, p. 2: the quote is on page 4, not on the page cited.\n" in report
    )
    # the evidence prints this check's result, not the one recorded with the answer
    assert '(p. 1: "We introduce LongBench, a benchmark"; quote check: not_found; person)' in report
    assert '"All code and data are released"; quote check: wrong_page; person)' in report
    # the Q1 theme and contradiction cite p-long, whose Q1 quote failed
    assert [(c.kind, c.paper_id, c.status) for c in checks.untraced] == [
        ("theme", "p-long", "quote_failed"),
        ("contradiction", "p-long", "quote_failed"),
    ]
    assert "- Citations: 4 checked; 2 rest on a quote that was found, 2 do not." in report
    assert "No failures were found." not in report
    assert (
        "### Citations without a quote that was found\n\n"
        f'- Q1, theme "Shared benchmark": [{long}] has an answer to Q1, but its quote was not '
        "found where cited.\n"
        f'- Q1, contradiction "They disagree on the effect of length.": [{long}] has an answer '
        "to Q1, but its quote was not found where cited.\n" in report
    )

    flow.store.write_pages("p-two", [PageText(page=1, text="   ")])
    report, checks = _checked(flow)
    assert {q.status for q in checks.quotes if q.paper_id == "p-two"} == {"no_text"}
    assert f"- [{two}] Q1, p. 1: the paper has no text to check the quote against." in report
    assert "quote check: no_text; person)" in report


def test_a_citation_of_a_paper_that_does_not_report_on_the_question(flow: ProjectFlow) -> None:
    two = _keys(flow)["p-two"]
    q2 = {
        "question_id": "Q2",
        "summary": "Code is released.",
        "themes": [
            {
                "name": 'Open "code"\nfor <b>all</b> & p-long',
                "description": "Both release.",
                "papers": ["p-two"],
            },
            {"name": "x" * 200, "description": "One releases.", "papers": ["p-long"]},
        ],
    }
    report, checks = _checked(flow, _output(Q2=q2))
    # p-two has checked quotes for Q1 and Q3, but said "not reported" to Q2: that does not count
    (untraced,) = checks.untraced
    assert (untraced.question_id, untraced.paper_id, untraced.status) == (
        "Q2",
        "p-two",
        "not_reported",
    )
    # the theme's name is agent text: one line, no raw HTML, a paper id shown as its key
    assert (
        f"- Q2, theme \"Open 'code' for &lt;b&gt;all&lt;/b&gt; &amp; [{_keys(flow)['p-long']}]\": "
        f"[{two}] answers Q2 as not reported, so no quote backs the citation.\n" in report
    )
    assert "<b>" not in report
    assert "- Citations: 6 checked; 5 rest on a quote that was found, 1 does not." in report
    long_label = next(
        c.label for c in checks.citations if c.paper_id == "p-long" and "x" in c.label
    )
    assert len(long_label) == 80 and long_label.endswith("…")


def test_a_paper_named_only_in_the_prose_needs_any_found_quote(flow: ProjectFlow) -> None:
    two = _keys(flow)["p-two"]
    output = {
        "overview": "One paper stands out (p-two).",
        "questions": [
            {"question_id": qid, "summary": "Nothing more."} for qid in ("Q1", "Q2", "Q3")
        ],
    }
    report, checks = _checked(flow, output)
    assert [(c.kind, c.question_id, c.paper_id, c.status) for c in checks.citations] == [
        ("prose", None, "p-two", "supported")
    ]
    flow.store.write_pages("p-two", [PageText(page=n, text="Other words.") for n in (1, 2, 3)])
    report, checks = _checked(flow, output)
    assert [c.status for c in checks.citations] == ["quote_failed"]
    assert (
        f"- Named in the text: [{two}] has answers, but none of their quotes was found where "
        "cited.\n" in report
    )


def test_a_question_answered_across_the_papers_takes_any_quote_of_the_paper(
    flow: ProjectFlow,
) -> None:
    from tests.core.test_gap_questions import RQ_PROTOCOL, _synthesis

    output = _synthesis()
    gap = next(q for q in output["questions"] if q["question_id"] == "Q4")
    gap["themes"] = [{"name": "Untested", "description": "Long inputs.", "papers": ["p-two"]}]
    synthesis = synthesis_from_output(output, RQ_PROTOCOL, INCLUDED)
    checks = report_with_checks(synthesis, flow.store, RQ_PROTOCOL)[1]
    across = [c for c in checks.citations if c.question_id == "Q4"]
    # Q4 is not asked of each paper, so p-two has no answer to it; its other quotes stand
    assert [(c.paper_id, c.scope, c.status) for c in across] == [("p-two", "any", "supported")]
    # the reasons for a failure do not speak of "an answer to Q4": no paper is asked Q4
    key = _keys(flow)["p-two"]
    flow.store.write_pages("p-two", [PageText(page=n, text="Other words.") for n in (1, 2, 3)])
    report = report_with_checks(synthesis, flow.store, RQ_PROTOCOL)[0]
    assert (
        f'- Q4, theme "Untested": [{key}] has answers, but none of their quotes was found '
        "where cited.\n" in report
    )
    flow.answer(
        [("p-two", "Q1", False, "", None, None), ("p-two", "Q3", False, "", None, None)], by=HUMAN
    )
    report = report_with_checks(synthesis, flow.store, RQ_PROTOCOL)[0]
    assert (
        f'- Q4, theme "Untested": [{key}] has no answer with a quote to any question.\n' in report
    )


def test_a_question_with_no_answer_for_the_paper_is_not_called_not_reported(
    tmp_path: Path,
) -> None:
    from tests.stages.test_review import _to_review

    flow = ProjectFlow.create(tmp_path, "synth", "Synthesis demo", "scoping")
    _to_review(flow, start=False, blank=False)  # no answers at all
    report, checks = _checked(flow)
    assert {c.status for c in checks.citations} == {"not_answered"}
    key = _keys(flow)["p-two"]
    assert f'- Q1, theme "Shared benchmark": [{key}] has no answer to Q1.\n' in report


def test_the_run_reports_the_failures_where_the_person_approves(flow: ProjectFlow) -> None:
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    flow.store.write_pages("p-long", [PageText(page=n, text="Other words.") for n in (1, 2, 3)])
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome = run_synthesis(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    assert outcome.ok and (outcome.quotes_failed, outcome.citations_untraced) == (2, 2)
    submitted = [e for e in flow.store.read("events") if e.kind == "stage.submit"][-1]
    assert submitted.data["summary"].endswith(
        "2 papers cited; checks: 2 quotes not found where cited, 2 citations without a found quote"
    )
    assert "### Quotes not found where cited" in flow.store.read_latest("report")[1]  # type: ignore[index]


def test_a_clean_run_says_nothing_extra_in_its_summary(flow: ProjectFlow) -> None:
    assert PAGES  # the fixture's own text: every quote is in it
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome = run_synthesis(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    assert outcome.ok and (outcome.quotes_failed, outcome.citations_untraced) == (0, 0)
    submitted = [e for e in flow.store.read("events") if e.kind == "stage.submit"][-1]
    assert submitted.data["summary"].endswith("2 papers cited")
