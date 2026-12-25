"""Papers done and papers left for a stage, counted from the log (H13-3a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.flow import ProjectFlow
from literate.core.fulltext import decide_fulltext, record_retrieval
from literate.core.models import Event, PageText, PaperRecord
from literate.core.progress import Progress, stage_progress
from literate.core.stages import CHECKPOINTS
from literate.core.store import ProjectStore
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeTurn
from tests.core.test_h8_contract import _decision
from tests.stages import test_appraisal, test_review
from tests.stages.test_filter import HUMAN
from tests.stages.test_fulltext import to_fulltext


def _counts(store: ProjectStore, checkpoint: str) -> tuple[int, int]:
    found = stage_progress(store, checkpoint)
    assert found is not None and found.checkpoint == checkpoint
    return found.done, found.total


@pytest.fixture
def library(tmp_path: Path) -> ProjectStore:
    """A systematic project with four papers; ``a`` and ``b`` have their text."""
    store = ProjectStore.create(tmp_path, "sys", "Review", "systematic")
    for paper in ("a", "b"):  # as ingestion leaves a paper whose text it read
        key = store.write_pages(paper, [PageText(page=1, text=f"Text of {paper}.")])
        store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}", text_path=key))
    for paper in ("c", "d"):
        store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}"))
    return store


@pytest.mark.parametrize("checkpoint", ["gather.upload", "gather.search", "gather.snowball"])
def test_gather_counts_the_papers_whose_text_was_read(
    library: ProjectStore, checkpoint: str
) -> None:
    found = stage_progress(library, checkpoint)
    assert found == Progress(
        checkpoint=checkpoint, unit="papers", done=2, total=4, what="text read"
    )


def test_filter_counts_each_paper_the_agent_or_a_person_decided(library: ProjectStore) -> None:
    assert _counts(library, "filter") == (0, 4)
    library.append("decisions", _decision("a", "filter", "include", "filter-agent"))
    assert _counts(library, "filter") == (1, 4)
    library.append("decisions", _decision("a", "filter", "exclude", HUMAN))  # the same paper
    library.append("decisions", _decision("b", "filter", "unsure", HUMAN))
    assert _counts(library, "filter") == (2, 4)
    # a decision at full text is not a title/abstract decision
    library.append("decisions", _decision("c", "filter.fulltext", "include", HUMAN))
    assert _counts(library, "filter") == (2, 4)
    found = stage_progress(library, "filter")
    assert found is not None and (found.what, found.unit) == ("screened", "papers")
    # the numbers only: no verdict, withheld or not, is in what the bar is given
    assert set(found.model_dump()) == {"checkpoint", "unit", "done", "total", "what"}


def test_a_send_back_voids_the_agents_decisions_not_the_persons(library: ProjectStore) -> None:
    library.append("decisions", _decision("a", "filter", "include", "filter-agent"))
    library.append("decisions", _decision("b", "filter", "include", "filter-agent"))
    library.append("decisions", _decision("b", "filter", "include", HUMAN))
    assert _counts(library, "filter") == (2, 4)
    library.append("events", Event(kind="stage.send_back", stage="filter", by=HUMAN))
    assert _counts(library, "filter") == (1, 4)  # b, by the person


def test_full_text_counts_reports_decided_of_those_retrieved(tmp_path: Path) -> None:
    flow = to_fulltext(tmp_path)  # inc, uns and nopdf go on to full text; exc was excluded
    store = flow.store
    assert _counts(store, "filter.fulltext") == (0, 3)
    decide_fulltext(store, "inc", "include", "I1", "read in full", HUMAN)
    assert _counts(store, "filter.fulltext") == (1, 3)
    record_retrieval(store, "nopdf", "not_retrieved", "no copy found", HUMAN)
    assert _counts(store, "filter.fulltext") == (1, 2)  # not retrieved: not there to assess
    found = stage_progress(store, "filter.fulltext")
    assert found is not None and found.what == "assessed"
    assert _counts(store, "filter") == (4, 4)  # the title/abstract step is unchanged by it


def test_review_counts_the_papers_with_every_question_answered(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow)
    assert _counts(flow.store, "review") == (0, 3)  # p-blank, p-long and p-two; p-out excluded
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome, _ = test_review._answer(flow, tracker, FakeTurn.final(test_review._output()))
    assert outcome.ok
    found = stage_progress(flow.store, "review")
    assert found is not None and (found.done, found.total, found.what) == (1, 3, "answered")


def test_review_before_a_protocol_has_nothing_done(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "new", "New", "scoping")
    assert _counts(store, "review") == (0, 0)
    assert _counts(store, "filter") == (0, 0) and _counts(store, "gather.upload") == (0, 0)


def test_appraisal_counts_studies_not_reports(tmp_path: Path) -> None:
    flow = test_appraisal.at_appraisal(tmp_path)  # s1 (reports a and b) and c; x excluded
    found = stage_progress(flow.store, "appraisal")
    assert found == Progress(
        checkpoint="appraisal", unit="studies", done=0, total=2, what="appraised"
    )
    outcome, _ = test_appraisal._run(flow)
    assert outcome.ok
    assert _counts(flow.store, "appraisal") == (2, 2)


@pytest.mark.parametrize("checkpoint", ["project", "scoping", "synthesis", "done"])
def test_a_checkpoint_with_no_per_paper_work_has_none(
    library: ProjectStore, checkpoint: str
) -> None:
    assert stage_progress(library, checkpoint) is None


def test_a_checkpoint_the_review_type_does_not_use_has_none(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "scope", "Scoping", "scoping")
    assert stage_progress(store, "filter.fulltext") is None
    assert stage_progress(store, "appraisal") is None
    assert stage_progress(store, "filter") is not None


def test_done_is_never_more_than_total(tmp_path: Path) -> None:
    flow = to_fulltext(tmp_path)
    store = flow.store
    # a decision for a paper that is not a candidate (excluded at title/abstract) is not counted
    store.append("decisions", _decision("exc", "filter.fulltext", "include", "fulltext-agent"))
    store.append("decisions", _decision("ghost", "filter", "include", "filter-agent"))
    for checkpoint in CHECKPOINTS:
        found = stage_progress(store, checkpoint)
        assert found is None or 0 <= found.done <= found.total, checkpoint
