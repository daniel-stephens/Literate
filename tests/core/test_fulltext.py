"""Full-text decisions, retrieval, studies, counts and the approval check (issue #383, H8-3a)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from literate.core.answers import AnswerError, human_answer
from literate.core.decisions import (
    FULLTEXT,
    OTHER,
    DecisionError,
    human_decision,
    included_papers,
)
from literate.core.flow import ProjectFlow
from literate.core.fulltext import (
    confirm_fulltext,
    decide_fulltext,
    fulltext_counts,
    link_reports,
    record_retrieval,
    review_papers,
)
from literate.core.machine import TransitionError
from literate.core.models import Decision, PageText, PaperRecord
from literate.core.protocol import protocol_from_yaml
from literate.export.fulltext import FULLTEXT_EXCLUDED, fulltext_excluded_csv
from literate.export.report import export_all
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime
from literate.stages.review import answer_paper
from tests.stages.test_filter import HUMAN, _to_filter
from tests.stages.test_fulltext import to_fulltext


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return to_fulltext(tmp_path)


def _decide(flow: ProjectFlow, paper: str, decision: str, criterion: str = "I1") -> None:
    decide_fulltext(flow.store, paper, decision, criterion, "read in full", HUMAN)


def test_a_person_excludes_with_exactly_one_reason(flow: ProjectFlow) -> None:
    for criterion in ("I1,E1", "manual", "E9", ""):
        with pytest.raises(DecisionError, match="exactly one reason"):
            _decide(flow, "inc", "exclude", criterion)
    record = decide_fulltext(flow.store, "inc", "exclude", OTHER, "A retracted paper.", HUMAN)
    assert record.stage == FULLTEXT and record.criterion == OTHER
    assert record.reason == "A retracted paper."
    with pytest.raises(DecisionError, match="not sought"):
        _decide(flow, "exc", "include")
    assert flow.store.read("decisions")[-1] == record  # nothing else was written


def test_a_not_retrieved_report_is_never_assessed_nor_excluded(flow: ProjectFlow) -> None:
    with pytest.raises(DecisionError):
        record_retrieval(flow.store, "nopdf", "not_retrieved", "  ", HUMAN)
    record_retrieval(flow.store, "nopdf", "not_retrieved", "the publisher has no copy", HUMAN)
    with pytest.raises(DecisionError, match="not retrieved"):
        _decide(flow, "nopdf", "exclude", "E1")
    _decide(flow, "inc", "include")
    _decide(flow, "uns", "exclude", "E2")
    counts = fulltext_counts(flow.store)
    assert counts.sought == 3 and counts.not_retrieved == 1 and counts.assessed == 2
    assert counts.excluded == {"E2": 1} and counts.undecided == 0
    assert counts.included_reports == 1 and counts.included_studies == 1


def test_counts_order_reasons_by_protocol_and_wait_for_pdfs(flow: ProjectFlow) -> None:
    _decide(flow, "uns", "exclude", "E2")
    _decide(flow, "inc", "exclude", "I1")
    counts = fulltext_counts(flow.store)
    assert list(counts.excluded) == ["I1", "E2"] and counts.undecided == 1


def _three_reports(tmp_path: Path) -> ProjectFlow:
    flow = to_fulltext(tmp_path)
    for paper in ("pre", "conf"):  # a preprint and a conference version of "inc"
        flow.store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}", year=2023))
    protocol = protocol_from_yaml(flow.store.read_version("protocol", 1))
    for paper in ("pre", "conf"):  # included at title and abstract (written past the gate)
        flow.store.append(
            "decisions",
            human_decision(flow.store, protocol, paper, "include", "manual", "v", HUMAN),
        )
    for paper in ("pre", "conf"):
        flow.store.write_pages(paper, [PageText(page=1, text=f"Full text of {paper}.")])
    link_reports(flow.store, ["pre", "conf", "inc"], primary="inc", by=HUMAN)
    _decide(flow, "inc", "include")
    _decide(flow, "conf", "include")
    flow.store.append(  # the agent's exclusion of a report of an included study
        "decisions",
        Decision(
            paper_id="pre",
            stage=FULLTEXT,
            decision="exclude",
            criterion="E2",
            reason="Reads as a review.",
            confidence=0.8,
            by="fulltext-agent",
            protocol_version=1,
        ),
    )
    return flow


def test_three_linked_reports_count_as_one_study_and_three_reports(tmp_path: Path) -> None:
    flow = _three_reports(tmp_path)
    counts = fulltext_counts(flow.store)
    assert counts.included_reports == 3 and counts.included_studies == 1
    assert counts.excluded == {}
    assert included_papers(flow.store) == ["conf", "inc"]  # the reports a person included
    assert review_papers(flow.store) == ["inc"]  # the study, once, by its primary report


def test_a_person_excluding_a_linked_report_is_an_exclusion_everywhere(flow: ProjectFlow) -> None:
    """H8-11 (B3): link A+B, include A, exclude B for E2."""
    import json

    from literate.export.report import PRISMA_JSON

    link_reports(flow.store, ["inc", "uns"], primary="inc", by=HUMAN)
    _decide(flow, "inc", "include")
    _decide(flow, "uns", "exclude", "E2")
    counts = fulltext_counts(flow.store)
    assert counts.excluded == {"E2": 1}
    assert counts.included_reports == 1 and counts.included_studies == 1
    rows = list(csv.DictReader(fulltext_excluded_csv(flow.store).splitlines()))
    assert [(r["id"], r["reason_id"]) for r in rows] == [("uns", "E2")]
    files, _ = export_all(flow.store)
    assert PRISMA_JSON in files
    prisma = json.loads(flow.store.read_report_artifact(PRISMA_JSON))
    column = prisma["other_methods"]  # the fixture's papers are uploaded
    assert column["reports_excluded"] == 1 and column["reports_excluded_by_reason"] == {"E2": 1}


def test_an_agent_exclusion_of_a_linked_report_stays_included(tmp_path: Path) -> None:
    """#439: fulltext_counts, fulltext_excluded.csv and prisma.json count it the same way."""
    import json

    from literate.export.report import PRISMA_JSON

    flow = _three_reports(tmp_path)  # only the agent excluded "pre"
    counts = fulltext_counts(flow.store)
    assert counts.included_reports == 3 and counts.excluded == {}
    export_all(flow.store)
    assert list(csv.DictReader(fulltext_excluded_csv(flow.store).splitlines())) == []
    prisma = json.loads(flow.store.read_report_artifact(PRISMA_JSON))
    column = prisma["other_methods"]  # the fixture's papers are uploaded
    assert column["reports_included"] == prisma["reports_of_included_studies"] == 3
    assert column["reports_excluded"] == 0 and column["reports_excluded_by_reason"] == {}
    assert prisma["studies_included"] == counts.included_studies == 1


def test_a_report_waiting_for_its_text_cannot_be_decided(flow: ProjectFlow) -> None:
    """H8-11 (B4): no text and not marked not retrieved."""
    with pytest.raises(TransitionError, match="nopdf is waiting for its full text"):
        _decide(flow, "nopdf", "include")
    assert all(d.paper_id != "nopdf" or d.stage != FULLTEXT for d in flow.store.read("decisions"))
    flow.store.write_pages("nopdf", [PageText(page=1, text="Full text of nopdf.")])
    _decide(flow, "nopdf", "include")
    assert fulltext_counts(flow.store).included_reports == 1


def test_confirming_a_waiting_report_is_refused(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H8-11 (B4): the confirm path refuses a report waiting for its text, as deciding does."""
    import literate.core.dual as dual

    monkeypatch.setattr(dual, "refuse_confirmation", lambda store: None)  # a one-reviewer type
    flow.store.append(
        "decisions",
        Decision(
            paper_id="nopdf",
            stage=FULLTEXT,
            decision="include",
            criterion="I1",
            reason="From the abstract.",
            confidence=0.6,
            by="fulltext-agent",
            protocol_version=1,
        ),
    )
    before = flow.store.read("decisions")
    with pytest.raises(TransitionError, match="nopdf is waiting for its full text"):
        confirm_fulltext(flow.store, ["nopdf"], HUMAN)
    assert flow.store.read("decisions") == before


def test_review_reads_the_study_once(tmp_path: Path) -> None:
    flow = _three_reports(tmp_path)
    record_retrieval(flow.store, "nopdf", "not_retrieved", "not available", HUMAN)
    _decide(flow, "uns", "exclude", "E1")
    flow.machine.start_drafting(FULLTEXT, by=HUMAN)
    flow.machine.submit(FULLTEXT, by=HUMAN)
    flow.approve(FULLTEXT, by=HUMAN)
    flow.machine.start_drafting("review", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=1.0)
    with pytest.raises(TransitionError, match="not included"):
        answer_paper(flow, FakeRuntime([], tracker), tracker, "conf")
    protocol = protocol_from_yaml(flow.store.read_version("protocol", 1))
    with pytest.raises(AnswerError, match="not an included paper"):
        human_answer(
            flow.store,
            protocol,
            "conf",
            "Q1",
            found=False,
            answer="",
            quote=None,
            page=None,
            by=HUMAN,
        )


def test_the_approval_check_waits_for_a_person_on_every_report(flow: ProjectFlow) -> None:
    flow.machine.start_drafting(FULLTEXT, by=HUMAN)
    flow.machine.submit(FULLTEXT, by=HUMAN)
    with pytest.raises(TransitionError, match="3 sought reports need a person"):
        flow.approve(FULLTEXT, by=HUMAN)
    _decide(flow, "inc", "include")
    _decide(flow, "uns", "unsure")
    record_retrieval(flow.store, "nopdf", "not_retrieved", "not available", HUMAN)
    with pytest.raises(TransitionError, match="1 sought reports need a person.*uns"):
        flow.approve(FULLTEXT, by=HUMAN)
    _decide(flow, "uns", "exclude", "E1")
    flow.approve(FULLTEXT, by=HUMAN)
    assert flow.machine.current_checkpoint == "review"
    assert included_papers(flow.store) == ["inc"]  # full-text inclusions, not title/abstract


def test_scoping_is_unchanged(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "sc", "Scoping", "scoping")
    _to_filter(flow, start=False)
    flow.decide([("p-abs", "include", "I1", "an evaluation")], by=HUMAN)
    assert included_papers(flow.store) == review_papers(flow.store) == ["p-abs"]
    assert fulltext_excluded_csv(flow.store).splitlines()[1:] == []


def test_excluded_reports_are_exported_with_their_reason(flow: ProjectFlow) -> None:
    record_retrieval(flow.store, "nopdf", "not_retrieved", "not available", HUMAN)
    _decide(flow, "inc", "exclude", "E1")
    decide_fulltext(flow.store, "uns", "exclude", OTHER, "A retracted paper.", HUMAN)
    files, _ = export_all(flow.store)
    assert FULLTEXT_EXCLUDED in files
    rows = list(csv.DictReader(flow.store.read_report_artifact(FULLTEXT_EXCLUDED).splitlines()))
    assert [(r["id"], r["reason_id"], r["reason_text"]) for r in rows] == [
        ("inc", "E1", "Not in English"),
        ("uns", OTHER, "other reason"),
    ]
    assert rows[1]["reason"] == "A retracted paper."  # nopdf is not an exclusion


def test_a_relink_does_not_replace_the_study_that_kept_the_id(tmp_path: Path) -> None:
    """#758: "inc" leaves its study, which keeps the id "inc"; a later link with "inc" as
    primary must not take that id from the two reports still linked under it."""
    from literate.core.studies import studies

    flow = _three_reports(tmp_path)  # study "inc": pre, conf, inc
    store = flow.store

    def linked() -> dict[str, list[str]]:
        return {
            sid: sorted(s.report_ids) for sid, s in studies(store).items() if len(s.report_ids) > 1
        }

    link_reports(store, ["inc", "uns"], primary="uns", by=HUMAN)
    assert linked() == {"inc": ["conf", "pre"], "uns": ["inc", "uns"]}
    included = fulltext_counts(store).included_studies
    link_reports(store, ["inc", "exc"], primary="inc", by=HUMAN)
    after = studies(store)
    assert linked() == {"pre": ["conf", "pre"], "inc": ["exc", "inc"]}  # "uns" is alone again
    assert after["pre"].primary_report == "pre" and after["inc"].primary_report == "inc"
    assert fulltext_counts(store).included_studies == included  # pre and conf still count once
    assert len(store.read("studies")) == 4  # append-only: two links, the move, the new link


def test_a_study_moves_first_when_its_own_new_id_is_held_by_another(tmp_path: Path) -> None:
    """Review of #764, R1-1: the id a moving study would take is itself held by a study its
    report left. That one moves first, or its reports would be unlinked in the same way."""
    from literate.core.studies import studies

    flow = _three_reports(tmp_path)  # study "inc": pre, conf, inc
    store = flow.store
    link_reports(store, ["uns", "inc"], primary="uns", by=HUMAN)  # "inc" keeps pre and conf
    link_reports(store, ["uns", "exc"], primary="exc", by=HUMAN)  # "uns" keeps only inc
    included = fulltext_counts(store).included_studies
    link_reports(store, ["uns", "exc"], primary="uns", by=HUMAN)  # "uns" must move to "inc"
    after = {sid: sorted(s.report_ids) for sid, s in studies(store).items()}
    assert after["pre"] == ["conf", "pre"]  # moved out of the way first, still one study
    assert after["inc"] == ["inc"]  # the study that held "uns", under its own report's id
    assert after["uns"] == ["exc", "uns"]
    assert fulltext_counts(store).included_studies == included


def test_a_moved_study_is_recorded_by_who_moved_it_and_when(tmp_path: Path) -> None:
    flow = _three_reports(tmp_path)
    store = flow.store
    link_reports(store, ["inc", "uns"], primary="uns", by=HUMAN)
    before = store.read("studies")
    link_reports(store, ["inc", "exc"], primary="inc", by="lee")
    moved = next(s for s in store.read("studies")[len(before) :] if s.study_id == "pre")
    assert moved.by == "lee"
    assert moved.time > before[0].time  # not the time of the link it copies


def test_a_study_moved_to_a_new_id_keeps_its_design(tmp_path: Path) -> None:
    from literate.core.studies import studies

    flow = _three_reports(tmp_path)
    store = flow.store
    first = studies(store)["inc"]
    store.append("studies", first.model_copy(update={"design": "rct", "design_reason": "says so"}))
    link_reports(store, ["inc", "uns"], primary="uns", by=HUMAN)
    link_reports(store, ["inc", "exc"], primary="inc", by=HUMAN)
    after = studies(store)
    assert (after["pre"].design, after["pre"].design_reason) == ("rct", "says so")
    assert after["inc"].design is None  # the new study does not take the other study's design


def test_a_link_after_the_primary_was_taken_out_keeps_the_studys_design(tmp_path: Path) -> None:
    """#795: the page takes a study's primary report out, then links the rest under another of
    them. The rest were recorded under the first of them with the design; the link under a
    different one takes the design from that study, as it takes in all of its reports."""
    from literate.core.fulltext import unlink_reports
    from literate.core.studies import studies

    flow = _three_reports(tmp_path)  # study "inc": pre, conf, inc
    store = flow.store
    first = studies(store)["inc"]
    store.append("studies", first.model_copy(update={"design": "rct", "design_reason": "says so"}))
    unlink_reports(store, ["inc"], by=HUMAN)
    rest = next(s for s in studies(store).values() if "conf" in s.report_ids)
    assert rest.design == "rct" and rest.study_id != "conf"  # under the first of the rest
    link_reports(store, ["conf", rest.study_id], primary="conf", by=HUMAN)
    after = studies(store)["conf"]
    assert (after.design, after.design_reason) == ("rct", "says so")

    # a link that takes in only part of such a study does not take its design: the primary report
    # "conf" is in the study under "pre" with the design, and the link leaves "pre" out
    other = _three_reports(tmp_path / "part")
    first = studies(other.store)["inc"]
    other.store.append("studies", first.model_copy(update={"design": "rct", "design_reason": "r"}))
    unlink_reports(other.store, ["inc"], by=HUMAN)
    holder = next(s for s in studies(other.store).values() if "conf" in s.report_ids)
    assert holder.design == "rct" and holder.study_id != "conf" and len(holder.report_ids) > 1
    link_reports(other.store, ["conf", "exc"], primary="conf", by=HUMAN)
    assert studies(other.store)["conf"].design is None


def _linked(store: object) -> dict[str, list[str]]:
    from literate.core.studies import studies

    found = studies(store).items()  # type: ignore[arg-type]
    return {sid: sorted(s.report_ids) for sid, s in found if len(s.report_ids) > 1}


def test_a_link_that_would_separate_linked_reports_is_refused(tmp_path: Path) -> None:
    """#772: linking "inc" with "exc", primary "inc", while "inc" is linked with pre and conf
    would replace that study and leave pre and conf on their own. It is refused, naming them."""
    flow = _three_reports(tmp_path)  # study "inc": pre, conf, inc
    store = flow.store
    records = len(store.read("studies"))
    with pytest.raises(DecisionError) as refused:
        link_reports(store, ["inc", "exc"], primary="inc", by=HUMAN)
    said = str(refused.value)
    assert '"Paper pre" (pre)' in said and '"Paper conf" (conf)' in said
    assert "add them to the link, or unlink them first" in said
    assert len(store.read("studies")) == records and _linked(store) == {
        "inc": ["conf", "inc", "pre"]
    }
    # adding them is allowed; so is a link that names the whole study and one more
    link_reports(store, ["inc", "exc", "pre", "conf"], primary="inc", by=HUMAN)
    assert _linked(store) == {"inc": ["conf", "exc", "inc", "pre"]}


def test_reports_are_taken_out_of_a_study_and_the_rest_stay_linked(tmp_path: Path) -> None:
    from literate.core.fulltext import unlink_reports
    from literate.core.studies import studies

    flow = _three_reports(tmp_path)
    store = flow.store
    first = studies(store)["inc"]
    store.append("studies", first.model_copy(update={"design": "rct", "design_reason": "says so"}))
    unlink_reports(store, ["conf"], by=HUMAN)
    assert _linked(store) == {"inc": ["inc", "pre"]}
    # the primary report itself: the rest is one study under the first of them, with the design
    link_reports(store, ["inc", "pre", "conf"], primary="inc", by=HUMAN)
    unlink_reports(store, ["inc"], by=HUMAN)
    assert _linked(store) == {"pre": ["conf", "pre"]}
    after = studies(store)
    assert after["pre"].design == "rct" and after["inc"].design is None
    assert after["inc"].report_ids == ["inc"]
    # now the link the first test refused goes through
    link_reports(store, ["inc", "exc"], primary="inc", by=HUMAN)
    assert _linked(store) == {"pre": ["conf", "pre"], "inc": ["exc", "inc"]}


def test_unlinking_is_checked(flow: ProjectFlow) -> None:
    from literate.core.fulltext import unlink_reports

    with pytest.raises(DecisionError, match="not linked to another report"):
        unlink_reports(flow.store, ["inc"], by=HUMAN)
    with pytest.raises(DecisionError, match="no paper"):
        unlink_reports(flow.store, ["nowhere"], by=HUMAN)
    with pytest.raises(DecisionError, match="at least one"):
        unlink_reports(flow.store, [], by=HUMAN)
    with pytest.raises(DecisionError):
        unlink_reports(flow.store, ["inc"], by="fulltext-agent")
    assert flow.store.read("studies") == []


def test_linking_is_checked(flow: ProjectFlow) -> None:
    with pytest.raises(DecisionError, match="at least two"):
        link_reports(flow.store, ["inc", "inc"], primary="inc", by=HUMAN)
    with pytest.raises(DecisionError, match="primary"):
        link_reports(flow.store, ["inc", "uns"], primary="exc", by=HUMAN)
    with pytest.raises(DecisionError):
        link_reports(flow.store, ["inc", "uns"], primary="inc", by="fulltext-agent")
    assert flow.store.read("studies") == []


def test_an_agent_decision_alone_never_settles_a_report(flow: ProjectFlow) -> None:
    from literate.runtime.fake import FakeTurn
    from literate.stages.fulltext import run_fulltext
    from tests.stages.test_fulltext import out

    record_retrieval(flow.store, "nopdf", "not_retrieved", "not available", HUMAN)
    tracker = CostTracker(flow.store, budget_usd=1.0)
    assert run_fulltext(flow, FakeRuntime([FakeTurn.final(out())], tracker), tracker).ok
    link_reports(flow.store, ["inc", "uns"], primary="inc", by=HUMAN)  # included by the agent
    with pytest.raises(TransitionError, match="2 sought reports need a person.*inc.*uns"):
        flow.approve(FULLTEXT, by=HUMAN)
    with pytest.raises(DecisionError, match="not retrieved"):
        decide_fulltext(flow.store, "nopdf", "include", "manual", "fits", HUMAN)
    with pytest.raises(DecisionError, match="screens blind"):  # one-click confirm is off (H8-4)
        confirm_fulltext(flow.store, ["inc"], HUMAN)
    decide_fulltext(flow.store, "inc", "include", "manual", "fits", HUMAN)  # settles linked "uns"
    flow.approve(FULLTEXT, by=HUMAN)
    assert flow.machine.current_checkpoint == "review"
