"""Tests of the head-to-head eval's extraction scores (#944) and its extract mode on the fake
runtime (#926). No model is called."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from literate.core.machine import AUTO_APPROVE_ENV
from literate.core.protocol import Question
from literate.eval_headtohead import load_key
from literate.eval_headtohead_extract import (
    AgentAnswer,
    ExtractResult,
    extraction_scores,
    load_gold_answers,
    quote_scores,
    run_extract,
    same_answer,
)
from literate.evaluation import EvalError
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.test_cli import SCOPING_OUTPUT
from tests.test_eval_headtohead import KEY, papers  # noqa: F401  (the PDFs fixture)

PROTOCOL = {
    "review_question": "Does sleep loss impair memory in adults?",
    "questions": [
        {"id": "Q1", "text": "Which memory outcome is measured?", "answer_type": "text"},
        {"id": "Q2", "text": "Design?", "answer_type": "category", "categories": ["RCT", "Cohort"]},
        {"id": "Q3", "text": "Were adults over 65 included?", "answer_type": "yes_no"},
        {"id": "Q4", "text": "How many participants?", "answer_type": "number"},
        {"id": "Q5", "text": "What is not yet known?", "kind": "gap"},
    ],
    "inclusion": [{"id": "I1", "text": "An empirical study of sleep and memory in adult humans."}],
    "exclusion": [{"id": "E1", "text": "Not an empirical study (an essay, a commentary)."}],
}
TABLE = {
    "source": "A made-up table for the tests.",
    "licence": "CC BY 4.0",
    "questions": ["Q1", "Q2", "Q3", "Q4"],
    "papers": {
        "alpha": {"Q1": "recall of word lists", "Q2": "RCT", "Q3": "Yes", "Q4": "24"},
        "beta": {"Q1": "face recognition", "Q2": "Cohort", "Q3": "No", "Q4": "1,200"},
    },
}


def _key(tmp_path: Path, papers: Path, table: dict | None = TABLE) -> tuple[Path, object]:  # noqa: F811
    folder = tmp_path / "key"
    folder.mkdir()
    shutil.copy(KEY / "papers.yaml", folder / "papers.yaml")
    (folder / "protocol.yaml").write_text(yaml.safe_dump(PROTOCOL))
    if table is not None:
        (folder / "extraction.yaml").write_text(yaml.safe_dump(table))
    return folder, load_key(folder, papers)


def _a(
    key: str, q: str, answer: str = "", found: bool = True, check: str | None = None
) -> AgentAnswer:
    quote = "q" if found else None
    return AgentAnswer(
        key=key, question=q, found=found, answer=answer, quote=quote, quote_check=check
    )  # type: ignore[arg-type]


ANSWERS = [
    _a("alpha", "Q1", "word-list recall", check="exact"),
    _a("alpha", "Q2", "rct", check="fuzzy"),
    _a("alpha", "Q3", "Yes", check="not_found"),
    _a("alpha", "Q4", "24"),
    _a("beta", "Q2", "RCT", check="wrong_page"),
    _a("beta", "Q3", found=False),
    _a("beta", "Q4", "1200", check="exact"),
    _a("gamma", "Q1", "something", check="exact"),  # not in the table: ignored by the scores
]


def test_the_scores_match_a_hand_computed_case(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    """alpha: Q2-Q4 correct, Q1 to the judge. beta: Q1 not answered, Q2 wrong, Q3 not reported,
    Q4 correct. Coded: 4 correct, 1 wrong, 1 missing of 6."""
    folder, key = _key(tmp_path, papers)
    gold = load_gold_answers(folder, key)  # type: ignore[arg-type]
    assert gold is not None and gold.kinds == {
        "Q1": "text",
        "Q2": "category",
        "Q3": "yes_no",
        "Q4": "number",
    }
    s = extraction_scores(gold, ANSWERS)
    assert s.papers == 2 and s.coded_elements == 6 and s.coded_accuracy == 0.667
    assert s.coded_ci95 is not None and s.coded_ci95[0] < 0.667 < s.coded_ci95[1]
    q = {k: (v.correct, v.wrong, v.missing, v.to_judge) for k, v in s.per_question.items()}
    assert q == {"Q1": (0, 0, 1, 1), "Q2": (1, 1, 0, 0), "Q3": (1, 0, 1, 0), "Q4": (2, 0, 0, 0)}
    assert [(w.key, w.question, w.gold, w.answer) for w in s.wrong] == [
        ("beta", "Q2", "Cohort", "RCT")
    ]
    assert [(j.key, j.gold, j.answer) for j in s.judge] == [
        ("alpha", "recall of word lists", "word-list recall"),
        ("beta", "face recognition", None),
    ]


def test_the_quote_checks_are_counted_over_found_answers() -> None:
    """Seven found answers: 3 exact, 1 fuzzy, 1 wrong page, 1 not found, 1 unchecked."""
    q = quote_scores(ANSWERS)
    assert (q.found_answers, q.exact, q.fuzzy, q.wrong_page, q.not_found, q.unchecked) == (
        7,
        3,
        1,
        1,
        1,
        1,
    )
    assert (q.verified_rate, q.not_found_rate) == (0.571, 0.143)
    assert quote_scores([]).verified_rate is None


def _q(kind: str, categories: list[str] | None = None) -> Question:
    extra = {"categories": categories} if categories else {}
    return Question(id="Q1", text="?", answer_type=kind, **extra)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("question", "gold", "answer", "same"),
    [
        (_q("category", ["Field Study", "Field Experiment"]), "Field Study", "field study", True),
        (
            _q("category", ["Field Study", "Field Experiment"]),
            "Field Study",
            "Field Experiment",
            False,
        ),
        (_q("category", ["<18", "≥18"]), "<18", "≥18", False),  # #944 review: punctuation counts
        (_q("category", ["C", "C++"]), "C", "C++", False),
        (_q("category", ["C", "C++"]), "C", "Rust", False),  # not a category: never a match
        (_q("yes_no"), "Yes", "YES", True),
        (_q("yes_no"), "Yes", "no", False),
        (_q("number"), "1,200", "1200", True),
        (_q("number"), "3.0", "3", True),
        (_q("number"), "24", "24 of 30", False),  # not a plain number: never a match
    ],
)
def test_coded_answers_are_compared_in_canonical_form(
    question: Question, gold: str, answer: str, same: bool
) -> None:
    assert same_answer(question, gold, answer) is same


def test_a_text_answer_is_never_compared_by_code() -> None:
    with pytest.raises(ValueError, match="not compared by code"):
        same_answer(_q("text"), "a", "a")


def test_a_key_without_a_table_has_no_extraction_scores(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    folder, key = _key(tmp_path, papers, table=None)
    assert load_gold_answers(folder, key) is None  # type: ignore[arg-type]


def _answer(q: str, value: str) -> dict:
    table = dict(TABLE["papers"])
    table["alpha"] = {**table["alpha"], q: value}
    return {"papers": table}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"questions": ["Q1", "Q9"]}, "no per-paper question Q9"),
        (
            {"papers": {**TABLE["papers"], "gamma": TABLE["papers"]["alpha"]}},
            "gamma is not an included",
        ),
        ({"papers": {"alpha": {"Q1": "x", "Q2": "RCT", "Q3": "Yes"}}}, "alpha must answer exactly"),
        ({"licence": None}, "cannot read"),
        ({"questions": []}, "cannot read"),  # #944 review: an empty table
        ({"papers": {}}, "cannot read"),
        ({"questions": ["Q1", "Q2", "Q2", "Q3", "Q4"]}, "Q2 are repeated"),
        ({"questions": ["Q5"], "papers": {"alpha": {"Q5": "x"}}}, "no per-paper question Q5"),
        # each coded answer held to its question's type, naming paper and question
        (_answer("Q2", "Case study"), "paper alpha, Q2: 'Case study' is not one of"),
        (_answer("Q3", "Partially"), "paper alpha, Q3: a yes_no answer"),
        (_answer("Q4", "24-30"), "paper alpha, Q4: a number answer"),
    ],
)
def test_a_table_that_does_not_fit_its_key_is_refused(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    change: dict,
    message: str,
) -> None:
    folder, key = _key(tmp_path, papers, table={**TABLE, **change})
    with pytest.raises(EvalError, match=message):
        load_gold_answers(folder, key)  # type: ignore[arg-type]


# --- the extract mode on the fake runtime (#926) -------------------------------------------

REVIEW_ANSWERS = {  # what the fake review agent answers; quotes are the PDFs' own sentence
    "alpha": {"Q1": "word-list recall", "Q2": "RCT", "Q3": "yes", "Q4": "24"},
    "beta": {"Q2": "RCT", "Q4": "1,200"},  # Q1 and Q3 not reported
}


def _extract_script(messages: list[Any]) -> FakeTurn:
    first = messages[0].content
    if "<papers>" in first:  # synthesis
        ids = re.findall(r"^- (p-[0-9a-f]{12}) \(", first, flags=re.M)
        theme = {"name": "Recall", "description": "Memory.", "papers": ids[:1]}
        questions = [{"question_id": "Q1", "summary": "Recall.", "themes": [theme]}]
        questions += [{"question_id": q, "summary": "Mixed."} for q in ("Q2", "Q3", "Q4", "Q5")]
        return FakeTurn.final({"overview": "Two sleep studies.", "questions": questions})
    if "Questions:\n" in first:  # review
        paper = "alpha" if "Study text of alpha." in first else "beta"
        quote = f"Study text of {paper}."
        given = REVIEW_ANSWERS[paper]
        answers: list[dict[str, Any]] = []
        for q in ("Q1", "Q2", "Q3", "Q4"):
            if q in given:
                answers.append(
                    {"question_id": q, "found": True, "answer": given[q], "quote": quote, "page": 1}
                )
            else:
                answers.append({"question_id": q, "found": False, "answer": ""})
        return FakeTurn.final({"answers": answers})
    if "Criteria:\n" in first:  # filter: keeps every paper
        checks = [{"id": "I1", "verdict": "met", "reason": "r"}]
        checks.append({"id": "E1", "verdict": "not_met", "reason": "r"})
        return FakeTurn.final({"checks": checks, "reason": "r", "confidence": 0.9})
    return FakeTurn.final(SCOPING_OUTPUT)


def _extract_runtime(tracker: Any) -> FakeRuntime:
    return FakeRuntime(_extract_script, tracker)


def test_an_extract_run_scores_its_answers_against_the_table(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run reviews only the two included papers, reaches done, and its answers score as by
    hand: alpha Q2-Q4 correct; beta Q2 wrong (RCT, the review says Cohort), Q3 not reported,
    Q4 correct (1,200). Coded: 4 correct, 1 wrong, 1 missing of 6. Every quote is the paper's."""
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    folder, _ = _key(tmp_path, papers)
    result = run_extract(
        tmp_path / "projects", folder, papers, _extract_runtime, slug="ex", model="fake-1"
    )
    assert result.stopped is None and result.reached == "done", result.stopped
    assert result.papers == 2 and {a.key for a in result.answers} == {"alpha", "beta"}
    s = result.extraction
    assert s is not None and (s.coded_elements, s.coded_accuracy) == (6, 0.667)
    assert [(w.key, w.question) for w in s.wrong] == [("beta", "Q2")]
    assert [(j.key, j.answer) for j in s.judge] == [("alpha", "word-list recall"), ("beta", None)]
    q = result.quotes
    assert q is not None and q.found_answers == 6 and q.exact == 6 and q.verified_rate == 1.0
    assert result.synthesis is not None and result.synthesis.ok
    assert result.report and "Two sleep studies." in result.report
    assert [e.run for e in result.cost_estimate] == ["scoping", "filter", "review", "synthesis"]


def test_an_extract_run_without_a_table_reports_quotes_only(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    folder, _ = _key(tmp_path, papers, table=None)
    result = run_extract(
        tmp_path / "projects", folder, papers, _extract_runtime, slug="ex", model="fake-1"
    )
    assert result.stopped is None and result.extraction is None and result.quotes is not None


def test_an_extract_run_that_fails_at_review_says_so(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The review agent fails every time: the run stops there, says so, and scores nothing."""
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")

    def broken(messages: list[Any]) -> FakeTurn:
        if "Questions:\n" in messages[0].content:
            return FakeTurn.failure("the model is down")
        return _extract_script(messages)

    folder, _ = _key(tmp_path, papers)
    result = run_extract(
        tmp_path / "projects", folder, papers, lambda t: FakeRuntime(broken, t), model="fake-1"
    )
    assert result.stopped is not None and result.stopped.startswith("review:")
    assert result.extraction is None and result.answers == () and result.report is None
    assert [e.run for e in result.cost_estimate] == ["scoping", "filter", "review"]


def test_an_extract_run_above_the_cap_writes_nothing(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    folder, _ = _key(tmp_path, papers)
    with pytest.raises(EvalError, match="above --max-usd"):
        run_extract(
            tmp_path / "projects", folder, papers, _extract_runtime, model="gpt-4.1-mini",
            max_usd=0.0001,
        )  # fmt: skip
    assert not (tmp_path / "projects").exists() or not any((tmp_path / "projects").iterdir())


def test_the_extract_command_writes_the_result(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate.cli import main

    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    monkeypatch.setattr(
        "literate.cli.make_runtime", lambda name, tracker, **kw: _extract_runtime(tracker)
    )
    folder, _ = _key(tmp_path, papers)
    out = tmp_path / "ex.json"
    args = ["extract", "--key", str(folder), "--papers", str(papers), "--slug", "ex"]
    args += ["--runtime", "fake", "--model", "fake-1", "--out", str(out)]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-headtohead", *args]) == 0
    written = ExtractResult.model_validate_json(out.read_text())
    assert written.extraction is not None and written.extraction.coded_accuracy == 0.667
    args[-2:] = ["--repeats", "2"]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-headtohead", *args]) == 2


@pytest.mark.parametrize("review", ["mohamed2026", "mu2026"])
def test_a_committed_extraction_table_fits_its_key(review: str) -> None:
    """#926: each committed table loads against its key's protocol and included papers (the PDFs
    are not in the repository, so the key is read without them)."""
    from literate.eval_headtohead import AnswerKey, PapersFile
    from literate.evaluation import load_protocol

    folder = Path(__file__).resolve().parents[1] / "eval" / "headtohead" / review
    listed = PapersFile.model_validate(yaml.safe_load((folder / "papers.yaml").read_text()))
    protocol, _ = load_protocol(folder / "protocol.yaml")
    key = AnswerKey(
        name=review,
        source=listed.source,
        licence=listed.licence,
        protocol=protocol,
        papers=listed.papers,
        files=(),
    )
    gold = load_gold_answers(folder, key)
    assert gold is not None and gold.licence.startswith("CC BY")
    assert set(gold.papers) == {p.key for p in listed.papers if p.decision == "include"}


def test_the_stand_in_verifies_the_sample_then_failed_quotes(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#926 review: a review sample of one paper (alpha) makes the review pause for a person;
    beta, outside it, quotes a sentence its PDF does not have. The stand-in verifies the sample,
    the run goes on, the failed quotes are verified so the review can be approved, the run
    reaches done, and what is scored is the agent's answers (beta's quotes count as not found)."""
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    from literate.core import answers as core_answers
    from literate.evaluation import paper_id_for
    from literate.stages import review as review_stage

    alpha = paper_id_for(papers / "alpha.pdf")
    monkeypatch.setattr(core_answers, "review_calibration_sample", lambda store: [alpha])
    monkeypatch.setattr(review_stage, "review_calibration_sample", lambda store: [alpha])
    monkeypatch.setattr(
        "literate.eval_headtohead_extract.review_calibration_sample", lambda store: [alpha]
    )
    paused = {"n": 0}
    real_verify = __import__("literate.evaluation", fromlist=["_verify_papers"])._verify_papers

    def counting(flow: Any, ids: set[str]) -> None:
        paused["n"] += 1
        real_verify(flow, ids)

    monkeypatch.setattr("literate.eval_headtohead_extract._verify_papers", counting)

    def made_up(messages: list[Any]) -> FakeTurn:
        turn = _extract_script(messages)
        first = messages[0].content
        if "Questions:\n" in first and "Study text of beta." in first:
            text = json.dumps(turn.output).replace(
                "Study text of beta.", "A sentence beta never wrote."
            )
            return FakeTurn.final(json.loads(text))
        return turn

    folder, _ = _key(tmp_path, papers)
    result = run_extract(
        tmp_path / "projects", folder, papers, lambda t: FakeRuntime(made_up, t), model="fake-1"
    )
    assert result.stopped is None and result.reached == "done", result.stopped
    assert paused["n"] >= 2  # the pause for the sample, then the whole sample after the review
    q = result.quotes
    assert q is not None and (q.exact, q.not_found) == (4, 2)  # beta's Q2 and Q4
    s = result.extraction
    assert s is not None and s.coded_accuracy == 0.667  # the agent's answers, unchanged
    assert (
        result.papers_answered == 2 and result.licence and result.extraction_licence == "CC BY 4.0"
    )


def test_a_review_stopped_part_way_is_scored_over_the_papers_answered(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#926 review: the review agent fails on beta every time, so the run stops in review with
    alpha answered; alpha's three coded answers are scored (all correct), not beta's as missing."""
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")

    def beta_fails(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        if "Questions:\n" in first and "Study text of beta." in first:
            return FakeTurn.failure("the model is down")
        return _extract_script(messages)

    folder, _ = _key(tmp_path, papers)
    result = run_extract(
        tmp_path / "projects", folder, papers, lambda t: FakeRuntime(beta_fails, t), model="fake-1"
    )
    assert result.stopped is not None and result.stopped.startswith("review:")
    assert result.papers_answered == 1
    s = result.extraction
    assert s is not None and s.papers == 1 and (s.coded_elements, s.coded_accuracy) == (3, 1.0)


def test_a_failed_synthesis_is_tried_again(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#926 review: one invalid synthesis output does not lose the report of a paid review."""
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    tries = {"n": 0}

    def once_bad(messages: list[Any]) -> FakeTurn:
        if "<papers>" in messages[0].content:
            tries["n"] += 1
            if tries["n"] == 1:
                return FakeTurn.final({"overview": "no questions"})
        return _extract_script(messages)

    folder, _ = _key(tmp_path, papers)
    result = run_extract(
        tmp_path / "projects", folder, papers, lambda t: FakeRuntime(once_bad, t), model="fake-1"
    )
    assert result.stopped is None and result.report is not None and tries["n"] >= 2


def test_a_run_stopped_before_review_has_no_extraction_score(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#926 review round 2: scoping fails every time, so no question is asked; the result has no
    extraction score (not 0.0 over the whole table) and no answered paper."""
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")

    def scoping_fails(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        if not any(m in first for m in ("<papers>", "Questions:\n", "Criteria:\n")):
            return FakeTurn.failure("the model is down")
        return _extract_script(messages)

    folder, _ = _key(tmp_path, papers)
    result = run_extract(
        tmp_path / "projects",
        folder,
        papers,
        lambda t: FakeRuntime(scoping_fails, t),
        model="fake-1",
    )
    assert result.stopped is not None and result.stopped.startswith("scoping:")
    assert result.extraction is None and result.papers_answered == 0
