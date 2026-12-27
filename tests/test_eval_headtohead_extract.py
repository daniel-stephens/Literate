"""Tests of the head-to-head eval's extraction scores (#944): pure functions, no model."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from literate.eval_headtohead import load_key
from literate.eval_headtohead_extract import (
    AgentAnswer,
    extraction_scores,
    load_gold_answers,
    quote_scores,
    same_answer,
)
from literate.evaluation import EvalError
from tests.test_eval_headtohead import KEY, papers  # noqa: F401  (the PDFs fixture)

PROTOCOL = {
    "review_question": "Does sleep loss impair memory in adults?",
    "questions": [
        {"id": "Q1", "text": "Which memory outcome is measured?", "answer_type": "text"},
        {"id": "Q2", "text": "Design?", "answer_type": "category", "categories": ["RCT", "Cohort"]},
        {"id": "Q3", "text": "Were adults over 65 included?", "answer_type": "yes_no"},
        {"id": "Q4", "text": "How many participants?", "answer_type": "number"},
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
    _a("alpha", "Q3", "yes.", check="not_found"),
    _a("alpha", "Q4", "24 participants"),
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


@pytest.mark.parametrize(
    ("kind", "gold", "answer", "same"),
    [
        ("category", "Field Study", "field study.", True),
        ("category", "Field Study", "Field Experiment", False),
        ("yes_no", "Yes", "YES", True),
        ("number", "1,200", "1200 adults", True),
        ("number", "3.0", "3", True),
        ("number", "24", "24 of 30", False),  # two numbers: never a match
        ("number", "24", "about two dozen", False),
    ],
)
def test_coded_answers_are_compared_by_their_type(
    kind: str, gold: str, answer: str, same: bool
) -> None:
    assert same_answer(kind, gold, answer) is same  # type: ignore[arg-type]


def test_a_text_answer_is_never_compared_by_code() -> None:
    with pytest.raises(ValueError, match="not compared by code"):
        same_answer("text", "a", "a")


def test_a_key_without_a_table_has_no_extraction_scores(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    folder, key = _key(tmp_path, papers, table=None)
    assert load_gold_answers(folder, key) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"questions": ["Q1", "Q9"]}, "no question Q9"),
        (
            {"papers": {**TABLE["papers"], "gamma": TABLE["papers"]["alpha"]}},
            "gamma is not an included",
        ),
        ({"papers": {"alpha": {"Q1": "x", "Q2": "RCT", "Q3": "Yes"}}}, "alpha must answer exactly"),
        ({"licence": None}, "cannot read"),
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
