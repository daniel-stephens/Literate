"""Papers done and papers left for a stage, counted from the log (H13-3a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.dual import hidden_verdicts
from literate.core.flow import ProjectFlow
from literate.core.fulltext import (
    decide_fulltext,
    fulltext_counts,
    link_reports,
    record_retrieval,
)
from literate.core.models import Event, PageText, PaperRecord
from literate.core.progress import Progress, stage_progress
from literate.core.stages import CHECKPOINTS
from literate.core.store import ProjectStore
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.fulltext import run_fulltext
from tests.core.test_h8_contract import _decision
from tests.stages import test_appraisal, test_review
from tests.stages.test_filter import HUMAN
from tests.stages.test_fulltext import out, to_fulltext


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
    assert set(found.model_dump()) == {"checkpoint", "unit", "done", "total", "what"}


@pytest.mark.parametrize("verdict", ["include", "unsure", "exclude"])
def test_a_withheld_verdict_counts_as_screened_and_moves_no_later_count(
    library: ProjectStore, verdict: str
) -> None:
    # review of #682, R1-1 and R1-3: two reviewers, so the agent's verdict is hidden until the
    # person decides the paper blind
    library.append("decisions", _decision("b", "filter", "include", HUMAN))
    later = ("filter.fulltext", "review", "appraisal")
    before = {checkpoint: stage_progress(library, checkpoint) for checkpoint in later}
    library.append("decisions", _decision("a", "filter", verdict, "filter-agent"))
    assert "a" in hidden_verdicts(library, "filter")
    assert _counts(library, "filter") == (2, 4)  # screened, whatever the verdict
    # the reports sought are the same whatever the verdict, and the stages after screening say
    # nothing while it is hidden: their totals are the papers included
    after = {checkpoint: stage_progress(library, checkpoint) for checkpoint in later}
    assert after == before
    # the stages after screening say nothing while screening is open: their totals are the
    # papers included
    assert before["filter.fulltext"] == Progress(
        checkpoint="filter.fulltext", unit="papers", done=0, total=1, what="assessed"
    )
    assert before["review"] is None and before["appraisal"] is None
    # once the person has decided the paper, it is a report sought like any other
    library.append("decisions", _decision("a", "filter", "include", HUMAN))
    assert hidden_verdicts(library, "filter") == set()
    assert _counts(library, "filter.fulltext") == (0, 2)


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


def test_full_text_agrees_with_the_pages_count_for_linked_reports(tmp_path: Path) -> None:
    # review of #682, R1-2: a report of an included study is assessed without its own decision
    flow = to_fulltext(tmp_path)
    store = flow.store
    link_reports(store, ["inc", "uns"], "inc", HUMAN)
    decide_fulltext(store, "inc", "include", "I1", "read in full", HUMAN)
    counts = fulltext_counts(store)
    assert (counts.assessed, counts.undecided) == (2, 1)  # uns with inc; nopdf still open
    assert _counts(store, "filter.fulltext") == (counts.assessed, counts.sought)


def test_a_withheld_full_text_verdict_counts_as_assessed(tmp_path: Path) -> None:
    flow = to_fulltext(tmp_path)
    store = flow.store
    for verdict, paper in (("include", "inc"), ("exclude", "uns")):
        agents = _decision(paper, "filter.fulltext", verdict, "fulltext-agent")
        version = store.meta.protocol_version
        store.append("decisions", agents.model_copy(update={"protocol_version": version}))
    assert hidden_verdicts(store, "filter.fulltext") == {"inc", "uns"}
    assert _counts(store, "filter.fulltext") == (2, 3)  # whatever the verdicts
    assert stage_progress(store, "review") is None  # the papers included are not to be shown
    assert stage_progress(store, "appraisal") is None


def test_review_and_appraisal_count_once_screening_is_approved(tmp_path: Path) -> None:
    # review of #682, R2-1: an agent's verdict on a report its study settled, or on one marked
    # not retrieved, never gets a person's decision; it must not keep the later counts away
    flow = to_fulltext(tmp_path)
    store = flow.store
    record_retrieval(store, "nopdf", "not_retrieved", "not available", HUMAN)
    tracker = CostTracker(store, budget_usd=1.0)
    assert run_fulltext(flow, FakeRuntime([FakeTurn.final(out())], tracker), tracker).ok
    link_reports(store, ["inc", "uns"], "inc", HUMAN)
    decide_fulltext(store, "inc", "include", "manual", "fits", HUMAN)  # settles linked "uns"
    assert stage_progress(store, "review") is None  # still at full text
    flow.approve("filter.fulltext", by=HUMAN)
    assert flow.machine.current_checkpoint == "review"
    assert "uns" in hidden_verdicts(store, "filter.fulltext")  # no person ever decided it
    assert _counts(store, "review") == (0, 1)  # the study's primary report
    assert _counts(store, "appraisal") == (0, 1)  # one study
    assert _counts(store, "filter.fulltext") == (2, 2)
    # a go-back to screening opens it again
    flow.go_back("filter", by=HUMAN, note="look again")
    assert stage_progress(store, "review") is None and stage_progress(store, "appraisal") is None


def test_review_counts_the_papers_with_every_question_answered(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow)
    assert _counts(flow.store, "review") == (0, 3)  # p-blank, p-long and p-two; p-out excluded
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome, _ = test_review._answer(flow, tracker, FakeTurn.final(test_review._output()))
    assert outcome.ok
    found = stage_progress(flow.store, "review")
    assert found is not None and (found.done, found.total, found.what) == (1, 3, "answered")


def test_a_new_project_has_nothing_to_count(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "new", "New", "scoping")
    assert _counts(store, "filter") == (0, 0) and _counts(store, "gather.upload") == (0, 0)
    assert stage_progress(store, "review") is None  # screening has not been approved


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
