"""The review's progress from library to report (#965): each count with its ids, the blind
screening rules, and the gates' own lists."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.answers import review_open
from literate.core.appraisal import appraisal_open
from literate.core.dual import hidden_verdicts
from literate.core.flow import ProjectFlow
from literate.core.flowcounts import ReadOnce, review_flow
from literate.core.fulltext import decide_fulltext, link_reports, record_retrieval
from literate.core.machine import TransitionError
from literate.core.store import ProjectStore
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.fulltext import run_fulltext
from tests.core.test_h8_contract import _decision
from tests.core.test_progress import library  # noqa: F401  (the fixture)
from tests.stages import test_appraisal, test_review
from tests.stages.test_filter import HUMAN
from tests.stages.test_fulltext import out, to_fulltext


def _ids(found: Any) -> list[str] | None:
    return None if found is None else found.ids


def test_a_new_project(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "new", "New", "scoping")
    flow = review_flow(store)
    assert (flow.library.count, flow.duplicates_removed) == (0, 0)
    assert flow.title_abstract.screened.count == 0 and flow.title_abstract.excluded is not None
    assert flow.full_text is None  # a scoping review has no full-text step
    assert flow.included is None and flow.review is None and flow.appraisal is None
    assert flow.report.model_dump() == {"version": None, "state": "not_started"}


def test_title_and_abstract_counts_with_their_ids(library: ProjectStore) -> None:  # noqa: F811
    library.append("decisions", _decision("a", "filter", "exclude", HUMAN))
    library.append("decisions", _decision("b", "filter", "include", HUMAN))
    ta = review_flow(library).title_abstract
    assert (_ids(ta.screened), _ids(ta.excluded), _ids(ta.left)) == (["a", "b"], ["a"], ["c", "d"])
    assert review_flow(library).library.ids == ["a", "b", "c", "d"]


@pytest.mark.parametrize("verdict", ["include", "unsure", "exclude"])
def test_a_hidden_verdict_moves_no_count_but_screened(
    library: ProjectStore,  # noqa: F811
    verdict: str,
) -> None:
    """Two reviewers: the agent's verdict on ``a`` is hidden until the person decides it. ``a``
    is screened; the exclusions are null (a count would give the verdict away); ``a`` is not
    sought at full text; the included set stays null while screening is open."""
    library.append("decisions", _decision("b", "filter", "include", HUMAN))
    before = review_flow(library)
    library.append("decisions", _decision("a", "filter", verdict, "filter-agent"))
    assert "a" in hidden_verdicts(library, "filter")
    after = review_flow(library)
    assert _ids(after.title_abstract.screened) == ["a", "b"]
    assert after.title_abstract.excluded is None
    assert after.full_text == before.full_text and _ids(after.full_text.sought) == ["b"]  # type: ignore[union-attr]
    assert after.included is None and after.review is None


def test_full_text_counts_with_the_exclusions_by_reason(tmp_path: Path) -> None:
    flow = to_fulltext(tmp_path)  # inc, uns and nopdf go on to full text; exc was excluded
    store = flow.store
    record_retrieval(store, "nopdf", "not_retrieved", "no copy found", HUMAN)
    decide_fulltext(store, "inc", "include", "I1", "read in full", HUMAN)
    ft = review_flow(store).full_text
    assert ft is not None
    assert (_ids(ft.sought), _ids(ft.not_retrieved)) == (["inc", "nopdf", "uns"], ["nopdf"])
    assert (_ids(ft.read), _ids(ft.left)) == (["inc"], ["uns"])
    assert ft.excluded == []
    decide_fulltext(store, "uns", "exclude", "E2", "no data reported", HUMAN)
    ft = review_flow(store).full_text
    assert ft is not None and ft.excluded is not None
    assert [e.model_dump() for e in ft.excluded] == [
        {"reason": "E2", "text": "No data", "count": 1, "ids": ["uns"]}
    ]
    assert _ids(ft.left) == []


def test_a_hidden_full_text_verdict_nulls_the_exclusions(tmp_path: Path) -> None:
    flow = to_fulltext(tmp_path)
    store = flow.store
    agents = _decision("uns", "filter.fulltext", "exclude", "fulltext-agent")
    store.append(
        "decisions", agents.model_copy(update={"protocol_version": store.meta.protocol_version})
    )
    assert "uns" in hidden_verdicts(store, "filter.fulltext")
    ft = review_flow(store).full_text
    assert ft is not None and ft.excluded is None
    assert "uns" in _ids(ft.read) and "uns" not in _ids(ft.left)  # type: ignore[operator]


def test_review_left_to_check_is_the_gates_list(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow, blank=False)  # p-long and p-two included
    tracker = CostTracker(flow.store, budget_usd=5.0)
    for paper in ("p-long", "p-two"):
        outcome, _ = test_review._answer(
            flow, tracker, FakeTurn.final(test_review._output()), paper=paper
        )
        assert outcome.ok
    store = flow.store
    found = review_flow(store)
    assert found.included is not None and found.review is not None
    review = found.review
    assert review.papers == 2 and _ids(review.answered) == ["p-long", "p-two"]
    assert review.checks == "spot" and review.checked.count == 0  # the calibration sample waits
    assert _ids(review.left_to_check) == review_open(store).papers_to_check() == ["p-long", "p-two"]
    flow.machine.submit("review", by="review-agent")
    with pytest.raises(TransitionError) as refused:  # Approve refuses on the same papers
        flow.approve("review", by=HUMAN)
    assert "calibration is incomplete (p-long, p-two" in str(refused.value)


def test_appraisal_left_to_confirm_is_the_gates_list(tmp_path: Path) -> None:
    flow = test_appraisal.at_appraisal(tmp_path)  # s1 (reports a and b) and c; x excluded
    found = review_flow(flow.store).appraisal
    assert found is not None and found.studies == 2 and found.judged.count == 0
    assert found.not_judged.count == 2
    outcome, _ = test_appraisal._run(flow)
    assert outcome.ok
    found = review_flow(flow.store).appraisal
    assert found is not None and found.judged.count == 2
    assert _ids(found.left_to_confirm) == appraisal_open(flow.store).studies_to_confirm()
    assert found.confirmed.count + found.left_to_confirm.count == found.judged.count


def test_screening_open_again_after_a_go_back_hides_the_final_set(tmp_path: Path) -> None:
    flow = to_fulltext(tmp_path)
    store = flow.store
    record_retrieval(store, "nopdf", "not_retrieved", "not available", HUMAN)
    tracker = CostTracker(store, budget_usd=1.0)
    assert run_fulltext(flow, FakeRuntime([FakeTurn.final(out())], tracker), tracker).ok
    link_reports(store, ["inc", "uns"], "inc", HUMAN)
    decide_fulltext(store, "inc", "include", "manual", "fits", HUMAN)
    flow.approve("filter.fulltext", by=HUMAN)
    assert "uns" in hidden_verdicts(store, "filter.fulltext")  # never decided: its study settled it
    found = review_flow(store)
    assert _ids(found.included) == ["inc", "uns"]  # both reports of the study
    # review of #971, R1-2: verdicts on reports settled otherwise give nothing away
    assert found.full_text is not None and found.full_text.excluded == []
    flow.go_back("filter", by=HUMAN, note="look again")
    assert review_flow(store).included is None


def test_the_logs_are_read_once(library: ProjectStore) -> None:  # noqa: F811
    reads: list[str] = []
    original = library.read

    def counting(name: Any) -> Any:
        reads.append(name)
        return original(name)

    library.read = counting  # type: ignore[method-assign]
    review_flow(library)
    assert reads and len(reads) == len(set(reads))
    once = ReadOnce(library)
    first = once.read("events")
    first.append("x")
    assert "x" not in once.read("events")  # each caller gets its own list


def test_a_hidden_verdict_on_a_report_not_retrieved_is_counted_once(tmp_path: Path) -> None:
    """Review of #971, R1-1: the agent screened ``nopdf``, then a person marked it not
    retrieved without deciding it; it is not retrieved, not read, and the lists add up."""
    flow = to_fulltext(tmp_path)
    store = flow.store
    agents = _decision("nopdf", "filter.fulltext", "include", "fulltext-agent")
    version = store.meta.protocol_version
    store.append("decisions", agents.model_copy(update={"protocol_version": version}))
    record_retrieval(store, "nopdf", "not_retrieved", "no copy found", HUMAN)
    assert "nopdf" in hidden_verdicts(store, "filter.fulltext")
    ft = review_flow(store).full_text
    assert ft is not None
    lists = [_ids(ft.not_retrieved), _ids(ft.read), _ids(ft.left)]
    assert lists == [["nopdf"], [], ["inc", "uns"]]
    assert sorted(p for ids in lists for p in ids or []) == sorted(_ids(ft.sought) or [])
    assert ft.excluded == []  # its verdict cannot change the exclusions


def _reads(store: ProjectStore) -> list[str]:
    reads: list[str] = []
    original = store.read

    def counting(name: Any) -> Any:
        reads.append(name)
        return original(name)

    store.read = counting  # type: ignore[method-assign]
    return reads


def test_the_logs_are_read_once_at_review_and_appraisal(tmp_path: Path) -> None:
    """Review of #971, R1-3: with review and appraisal counted, each log is still read once."""
    flow = test_appraisal.at_appraisal(tmp_path / "appraisal")
    reads = _reads(flow.store)
    assert review_flow(flow.store).appraisal is not None
    assert {"appraisals", "studies"} <= set(reads) and len(reads) == len(set(reads))
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    test_review._answer(flow, tracker, FakeTurn.final(test_review._output()))
    reads = _reads(flow.store)
    assert review_flow(flow.store).review is not None
    assert "answers" in reads and len(reads) == len(set(reads))
