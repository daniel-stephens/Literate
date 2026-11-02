"""People's answers (verify, edit, answer) and review notes (issue H4-2a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.answers import AnswerError, final_answers, latest_human_answers
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import Decision
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.review import run_review
from tests.stages.test_review import HUMAN, _output, _to_review, verify_all


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``review``, awaiting review: the agent answered p-long and p-two."""
    flow = ProjectFlow.create(tmp_path, "people", "People", "scoping")
    _to_review(flow, start=False, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    turns = [FakeTurn.final(_output()), FakeTurn.final(_output())]
    runtime = FakeRuntime(lambda messages: turns.pop(0) if turns else None, tracker)
    assert run_review(flow, runtime, tracker).ok
    return flow


def _row(**changes: Any) -> tuple[str, str, bool, str, str | None, int | None]:
    row: dict[str, Any] = {
        "paper": "p-long",
        "question": "Q1",
        "found": True,
        "answer": "LongBench v2",
        "quote": "We introduce LongBench, a benchmark",
        "page": 1,
    }
    row.update(changes)
    return (row["paper"], row["question"], row["found"], row["answer"], row["quote"], row["page"])


def test_verify_copies_the_agents_answer_as_the_persons(flow: ProjectFlow) -> None:
    record = flow.verify("p-long", "Q2", by="lee")
    assert record.by == "lee" and record.verified_by == "lee"
    assert (record.answer, record.page, record.quote_check) == ("yes", 3, "fuzzy")
    final = final_answers(flow.store)["p-long"]
    assert final["Q2"].source == "person" and final["Q1"].source == "agent"
    with pytest.raises(AnswerError, match="no current agent answer to verify for p-out Q1"):
        flow.verify("p-out", "Q1", by="lee")


def test_a_persons_own_answer_is_quote_checked(flow: ProjectFlow) -> None:
    (exact,) = flow.answer([_row()], by=HUMAN)
    assert exact.by == HUMAN and exact.verified_by == HUMAN and exact.quote_check == "exact"
    (wrong,) = flow.answer([_row(quote="I made this quote up entirely", page=2)], by=HUMAN)
    assert wrong.quote_check == "not_found"  # a person's failed quote is visible too
    (absent,) = flow.answer(
        [_row(question="Q3", found=False, answer="", quote=None, page=None)], by=HUMAN
    )
    assert not absent.found and absent.answer == "not reported" and absent.quote_check is None
    assert final_answers(flow.store)["p-long"]["Q1"].answer.quote_check == "not_found"  # newest


@pytest.mark.parametrize(
    ("row", "by", "error", "message"),
    [
        (_row(paper="p-out"), HUMAN, AnswerError, "p-out is not an included paper"),
        (_row(question="Q9"), HUMAN, AnswerError, "Q9 is not a question"),
        (_row(question="Q2", answer="maybe"), HUMAN, AnswerError, "yes or no"),
        (_row(quote=None), HUMAN, AnswerError, "needs a quote and a page"),
        (_row(page=None), HUMAN, AnswerError, "needs a quote and a page"),
        (_row(quote="x" * 1001), HUMAN, AnswerError, "longer than 1000"),
        (_row(), "review-agent", DecisionError, "a person's id"),
        (_row(), "agent", DecisionError, "human id"),
    ],
)
def test_bad_answers_write_nothing(
    flow: ProjectFlow, row: Any, by: str, error: type[Exception], message: str
) -> None:
    before = len(flow.store.read("answers"))
    with pytest.raises(error, match=message):
        flow.answer([row], by=by)
    assert len(flow.store.read("answers")) == before


def test_one_bad_row_writes_none(flow: ProjectFlow) -> None:
    before = len(flow.store.read("answers"))
    with pytest.raises(AnswerError, match=r"row 2 \(p-long Q9\)"):
        flow.answer([_row(), _row(question="Q9")], by=HUMAN)
    assert len(flow.store.read("answers")) == before


def test_people_answer_only_at_review(tmp_path: Path) -> None:
    early = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="recorded at review"):
        early.answer([_row()], by=HUMAN)
    with pytest.raises(TransitionError, match="recorded at review"):
        early.verify("p-long", "Q1", by=HUMAN)


def test_a_send_back_voids_only_the_agents_answers(flow: ProjectFlow) -> None:
    flow.verify("p-long", "Q1", by=HUMAN)
    flow.send_back("review", "redo Q2", by=HUMAN)
    final = final_answers(flow.store)
    assert set(final) == {"p-long"} and set(final["p-long"]) == {"Q1"}
    assert final["p-long"]["Q1"].source == "person"
    assert set(latest_human_answers(flow.store)) == {"p-long"}


def test_notes(flow: ProjectFlow) -> None:
    flow.write_note("p-long", "Strong benchmark; check the appendix.", by=HUMAN)
    flow.write_note("p-long", "Replaced note", by="lee")
    assert flow.store.read_note("p-long") == "Replaced note\n"
    assert flow.store.list_notes() == ["p-long"]
    events = [e for e in flow.store.read("events") if e.kind == "note.written"]
    assert [(e.by, e.data["paper_id"], e.data["chars"]) for e in events] == [
        (HUMAN, "p-long", 37),
        ("lee", "p-long", 13),
    ]
    with pytest.raises(AnswerError, match="no paper 'p-nope'"):
        flow.write_note("p-nope", "x", by=HUMAN)
    with pytest.raises(AnswerError, match="must not be blank"):
        flow.write_note("p-long", "  \n", by=HUMAN)
    with pytest.raises(DecisionError, match="a person's id"):
        flow.write_note("p-long", "x", by="review-agent")


def test_an_excluded_papers_stale_quote_does_not_block_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.machine import AUTO_APPROVE_ENV

    flow = ProjectFlow.create(tmp_path, "stale", "Stale", "scoping")
    _to_review(flow, start=False, blank=False)
    made_up = {**_output()["answers"][0], "quote": "Nothing like this is in the paper at all"}
    tracker = CostTracker(flow.store, budget_usd=5.0)
    repair_fails = FakeTurn.failure("the API is down")  # the quote stays not_found
    turns = [FakeTurn.final(_output(Q1=made_up)), repair_fails, FakeTurn.final(_output())]
    runtime = FakeRuntime(lambda messages: turns.pop(0) if turns else None, tracker)
    assert run_review(flow, runtime, tracker).ok
    flow.store.append(  # the inclusion of p-long is overturned after it was answered
        "decisions",
        Decision(
            paper_id="p-long",
            stage="filter",
            decision="exclude",
            criterion="I1",
            reason="on a second look",
            confidence=1.0,
            by=HUMAN,
            protocol_version=1,
        ),
    )
    verify_all(flow)
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    flow.approve("review", by="auto")
    assert flow.machine.current_checkpoint == "synthesis"


# ---- PR #94 round 1 ------------------------------------------------------------------------------


def test_a_persons_not_found_quote_blocks_auto(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.machine import AUTO_APPROVE_ENV

    flow.answer([_row(quote="A quote a person made up", page=1)], by=HUMAN)  # agent's was exact
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    with pytest.raises(TransitionError, match="cannot be auto-approved: answers in 1 paper"):
        flow.approve("review", by="auto")
    flow.answer([_row()], by=HUMAN)  # corrected: the final answer's quote is exact again
    verify_all(flow)
    flow.approve("review", by="auto")
    assert flow.machine.current_checkpoint == "synthesis"


def test_verify_refuses_a_paper_no_longer_included(flow: ProjectFlow) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id="p-long",
            stage="filter",
            decision="exclude",
            criterion="I1",
            reason="overturned",
            confidence=1.0,
            by=HUMAN,
            protocol_version=1,
        ),
    )
    with pytest.raises(AnswerError, match="no current agent answer to verify for p-long Q1"):
        flow.verify("p-long", "Q1", by=HUMAN)
