"""The systematic review contract (issue #381, H8-0): checkpoints per review type, the new records,
stage-aware screening decisions, studies and reports, and registered approval checks."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from literate.core import gates
from literate.core.decisions import (
    FULLTEXT,
    FULLTEXT_AGENT,
    OTHER,
    confirmation,
    final_decisions,
    fulltext_candidates,
    human_decision,
    included_papers,
    last_screening_stage,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import (
    Appraisal,
    Decision,
    Event,
    PaperRecord,
    ProjectMeta,
    Registration,
    Retrieval,
    SearchRun,
    Study,
)
from literate.core.protocol import Criterion, Outcome, Protocol, Question
from literate.core.stages import CHECKPOINTS
from literate.core.store import ProjectStore
from literate.core.studies import studies, study_of

HUMAN = "dana"


def _pass(machine: StageMachine, checkpoint: str) -> None:
    machine.start_drafting(checkpoint)
    machine.submit(checkpoint)
    machine.approve(checkpoint, by=HUMAN)


def _walk(machine: StageMachine) -> list[str]:
    """Pass every checkpoint until done; the checkpoints visited, in order."""
    seen = []
    while not machine.is_done:
        seen.append(machine.current_checkpoint)
        _pass(machine, machine.current_checkpoint)
    return seen


# ---- C1, C2: checkpoints per review type ---------------------------------------------------------


def test_scoping_never_enters_fulltext_or_appraisal(tmp_path: Path) -> None:
    for review_type in ("scoping", "rapid"):
        store = ProjectStore.create(tmp_path, review_type, "Review", review_type)
        seen = _walk(StageMachine(store))
        assert "filter.fulltext" not in seen and "appraisal" not in seen
        assert seen == [c for c in CHECKPOINTS if c not in ("filter.fulltext", "appraisal", "done")]


def test_systematic_passes_fulltext_and_appraisal(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "sys", "Review", "systematic")
    machine = StageMachine(store)
    assert machine.checkpoints == CHECKPOINTS
    seen = _walk(machine)
    assert seen[seen.index("filter") :] == [
        "filter",
        "filter.fulltext",
        "review",
        "appraisal",
        "synthesis",
    ]


def test_go_back_refuses_a_checkpoint_the_review_type_does_not_use(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Review", "scoping")
    machine = StageMachine(store)
    _walk(machine)
    with pytest.raises(TransitionError, match="does not use it"):
        machine.go_back("filter.fulltext", "look again", by=HUMAN)
    with pytest.raises(TransitionError, match="does not use it"):
        machine.go_back("appraisal", "look again", by=HUMAN)
    machine.go_back("filter", "look again", by=HUMAN)
    assert machine.current_checkpoint == "filter"


# ---- C3: stage-aware screening decisions ------------------------------------------------------

PROTOCOL = Protocol(
    review_question="How are LLMs evaluated?",
    questions=(Question(id="Q1", text="Which benchmark?"),),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    exclusion=(Criterion(id="E1", text="Not peer reviewed"), Criterion(id="E2", text="No data")),
)


def _decision(paper: str, stage: str, value: str, by: str, **kw: object) -> Decision:
    return Decision(
        paper_id=paper,
        stage=stage,
        decision=value,  # type: ignore[arg-type]
        criterion=str(kw.pop("criterion", "I1")),
        reason="because",
        confidence=1.0 if by == HUMAN else 0.8,
        by=by,
        protocol_version=0,
        **kw,  # type: ignore[arg-type]
    )


@pytest.fixture
def systematic(tmp_path: Path) -> ProjectStore:
    store = ProjectStore.create(tmp_path, "sys", "Review", "systematic")
    for paper in ("a", "b", "c", "d"):
        store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}"))
    return store


def test_fulltext_decisions_are_kept_apart_from_title_abstract(systematic: ProjectStore) -> None:
    store = systematic
    store.append("decisions", _decision("a", "filter", "include", "filter-agent"))
    store.append("decisions", _decision("b", "filter", "unsure", "filter-agent"))
    store.append("decisions", _decision("c", "filter", "exclude", "filter-agent"))
    store.append("decisions", _decision("d", "filter", "include", "filter-agent"))
    # uncertain records go on to full text; an exclusion does not
    assert fulltext_candidates(store) == ["a", "b", "d"]
    store.append("decisions", _decision("a", FULLTEXT, "include", FULLTEXT_AGENT))
    store.append("decisions", _decision("b", FULLTEXT, "exclude", FULLTEXT_AGENT, criterion="E1"))
    store.append("decisions", _decision("d", FULLTEXT, "include", HUMAN))
    assert set(latest_agent_decisions(store, FULLTEXT)) == {"a", "b"}
    assert set(latest_human_decisions(store, FULLTEXT)) == {"d"}
    assert set(latest_agent_decisions(store)) == {"a", "b", "c", "d"}  # filter by default
    assert final_decisions(store, FULLTEXT)["d"].source == "person"
    assert last_screening_stage(store) == "filter"  # full-text screening not yet begun
    entered = {"current_stage": FULLTEXT, "current_status": "not_started"}
    store.append("events", Event(kind="stage.approve", stage="filter", by=HUMAN, data=entered))
    store.update_meta(current_stage=FULLTEXT)
    assert last_screening_stage(store) == FULLTEXT
    assert included_papers(store) == ["a", "d"]  # the full-text inclusions
    assert included_papers(store, "filter") == ["a", "d"]
    with pytest.raises(ValueError, match="not a screening checkpoint"):
        latest_agent_decisions(store, "review")


def test_a_send_back_of_fulltext_voids_only_its_agent_decisions(systematic: ProjectStore) -> None:
    store = systematic
    store.append("decisions", _decision("a", "filter", "include", "filter-agent"))
    store.append("decisions", _decision("a", FULLTEXT, "include", FULLTEXT_AGENT))
    store.append("events", Event(kind="stage.send_back", stage=FULLTEXT, by=HUMAN, data={}))
    assert latest_agent_decisions(store, FULLTEXT) == {}
    assert set(latest_agent_decisions(store, "filter")) == {"a"}


def test_scoping_includes_are_filters(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Review", "scoping")
    store.write_paper(PaperRecord(id="a", title="A"))
    store.append("decisions", _decision("a", "filter", "include", "filter-agent"))
    assert last_screening_stage(store) == "filter"
    assert included_papers(store) == ["a"]


def test_a_person_may_exclude_at_fulltext_for_another_reason(systematic: ProjectStore) -> None:
    store = systematic
    other = human_decision(
        store, PROTOCOL, "a", "exclude", OTHER, "a retracted paper", HUMAN, stage=FULLTEXT
    )
    assert (other.stage, other.criterion) == (FULLTEXT, OTHER)
    with pytest.raises(ValueError, match="criterion"):
        human_decision(store, PROTOCOL, "a", "exclude", OTHER, "retracted", HUMAN)  # filter
    agent = _decision("b", FULLTEXT, "exclude", FULLTEXT_AGENT, criterion="E2")
    confirmed = confirmation(agent, HUMAN)
    assert (confirmed.stage, confirmed.criterion, confirmed.by) == (FULLTEXT, "E2", HUMAN)


def test_only_a_person_screens_blind_or_adjudicates() -> None:
    assert _decision("a", "filter", "include", HUMAN, blind=True).blind
    assert _decision("a", "filter", "include", HUMAN, role="adjudicate").role == "adjudicate"
    with pytest.raises(ValidationError, match="cannot set them"):
        _decision("a", "filter", "include", "filter-agent", blind=True)
    with pytest.raises(ValidationError, match="cannot set them"):
        _decision("a", "filter", "include", "filter-agent", role="adjudicate")


# ---- C4, C5, C7, C8, C9: records -----------------------------------------------------------------


def test_new_records_round_trip_and_old_ones_still_load(systematic: ProjectStore) -> None:
    store = systematic
    retrieval = Retrieval(paper_id="a", status="not_retrieved", reason="paywalled", by=HUMAN)
    study = Study(study_id="s1", report_ids=["a", "b"], primary_report="b", by=HUMAN)
    appraisal = Appraisal(
        id="ap1",
        study_id="s1",
        paper_id="b",
        tool="se-quality-2008",
        tool_version="1",
        item_id="Q1",
        judgement="yes",
        reason="The aims are stated.",
        quote="We aim to",
        page=2,
        quote_check="exact",
        by="appraisal-agent",
    )
    for log, record in (("retrievals", retrieval), ("studies", study), ("appraisals", appraisal)):
        store.append(log, record)  # type: ignore[arg-type]
        assert store.read(log) == [record]  # type: ignore[call-overload]
    old = json.loads(_decision("a", "filter", "include", HUMAN).model_dump_json())
    for added in ("blind", "role"):
        old.pop(added)
    assert Decision.model_validate(old).role == "screen"
    run = SearchRun(
        run_id="imp1",
        database="Scopus",
        query="TITLE-ABS-KEY(llm)",
        kind="import",
        file="scopus.ris",
        file_sha256="0" * 64,
        searched_on=date(2026, 12, 1),
        source_type="database",
        records_in_file=12,
    )
    assert SearchRun.model_validate_json(run.model_dump_json()) == run


def test_an_older_project_reads_the_added_logs_as_empty(systematic: ProjectStore) -> None:
    store = systematic
    for log in ("retrievals", "studies", "appraisals"):
        (store.path / f"{log}.jsonl").unlink()  # as a project made before H8 has them
    reopened = ProjectStore.open(store.path.parent, store.slug)
    assert reopened.read("studies") == []
    reopened.append(
        "retrievals", Retrieval(paper_id="a", status="retrieved", reason="pdf", by=HUMAN)
    )
    assert (store.path / "retrievals.jsonl").stat().st_mode & 0o777 == 0o600


def test_record_rules() -> None:
    with pytest.raises(ValidationError, match="primary_report"):
        Study(study_id="s", report_ids=["a"], primary_report="b", by=HUMAN)
    with pytest.raises(ValidationError, match="its reason"):
        Study(study_id="s", report_ids=["a"], primary_report="a", design="survey", by=HUMAN)
    base = dict(
        id="x", study_id="s", paper_id="a", tool="t", tool_version="1", item_id="Q1",
        judgement="cant_tell", reason="not reported", by=HUMAN,
    )  # fmt: skip
    assert Appraisal(**base).quote is None  # "not reported" needs no quote
    with pytest.raises(ValidationError, match="together"):
        Appraisal(**base, quote="text")
    with pytest.raises(ValidationError, match="needs a quote"):
        Appraisal(**base, quote_check="exact")
    meta = ProjectMeta(
        slug="s",
        name="n",
        review_type="systematic",
        settings_bundle="systematic",
        registration=Registration(registry="OSF", id="abc12", registered_on=date(2026, 12, 1)),
    )
    assert ProjectMeta.model_validate_json(meta.model_dump_json()) == meta
    with pytest.raises(ValidationError, match="unique"):
        Protocol(**{**PROTOCOL.model_dump(), "outcomes": [{"id": "O1", "name": "x"}] * 2})
    assert Outcome(id="O1", name="Accuracy").description is None


# ---- C5: studies and reports ---------------------------------------------------------------------


def test_unlinked_papers_are_studies_of_one_report(systematic: ProjectStore) -> None:
    assert list(studies(systematic)) == ["a", "b", "c", "d"]
    assert study_of(systematic, "c").report_ids == ["c"]


def test_linking_reports_makes_one_study(systematic: ProjectStore) -> None:
    store = systematic
    store.append(
        "studies", Study(study_id="s1", report_ids=["a", "b"], primary_report="a", by=HUMAN)
    )
    assert list(studies(store)) == ["s1", "c", "d"]
    assert study_of(store, "b").study_id == "s1"
    # linking b elsewhere takes it from s1, which keeps a; s1's primary stays
    store.append(
        "studies", Study(study_id="s2", report_ids=["b", "c"], primary_report="b", by=HUMAN)
    )
    current = studies(store)
    assert current["s1"].report_ids == ["a"] and current["s2"].report_ids == ["b", "c"]
    # a newer record of s1 replaces its older one
    store.append(
        "studies", Study(study_id="s1", report_ids=["a", "d"], primary_report="d", by=HUMAN)
    )
    current = studies(store)
    assert current["s1"].report_ids == ["a", "d"] and current["s1"].primary_report == "d"
    assert sorted(current) == ["s1", "s2"]


# ---- C10: registered approval checks -------------------------------------------------------------


def test_a_registered_check_blocks_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(gates.APPROVAL_CHECKS, "project", [])  # never replace the whole dict
    flow = ProjectFlow.create(tmp_path, "demo", "Review", "scoping")

    @gates.approval_check("project")
    def not_yet(store: ProjectStore, by: str) -> str | None:
        return "2 papers lack a reason" if by == HUMAN else None

    gates.approval_check("project")(not_yet)  # registering twice runs it once
    assert gates.APPROVAL_CHECKS["project"] == [not_yet]
    events = len(flow.store.read("events"))
    with pytest.raises(TransitionError, match="cannot approve project: 2 papers lack a reason"):
        flow.approve("project", by=HUMAN)
    assert len(flow.store.read("events")) == events  # nothing written
    flow.approve("project", by="lee")
    assert flow.machine.current_checkpoint == "scoping"


def test_fulltext_cannot_be_approved_with_candidates_undecided(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "sys", "Review", "systematic")
    machine = flow.machine
    for paper in ("a", "b", "c"):
        flow.store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}"))
    flow.approve("project", by=HUMAN)  # created awaiting review
    while machine.current_checkpoint != "filter":
        _pass(machine, machine.current_checkpoint)
    flow.store.append("decisions", _decision("a", "filter", "include", HUMAN))
    flow.store.append("decisions", _decision("b", "filter", "unsure", HUMAN))
    flow.store.append("decisions", _decision("c", "filter", "exclude", HUMAN, criterion="E1"))
    assert included_papers(flow.store) == ["a"]  # full text not begun: title/abstract's
    _pass(machine, "filter")
    machine.start_drafting(FULLTEXT)
    machine.submit(FULLTEXT)
    assert included_papers(flow.store) == []  # full text begun: its own inclusions
    with pytest.raises(TransitionError, match=r"\(a, b\)"):
        flow.approve(FULLTEXT, by=HUMAN)
    blind = _decision("a", FULLTEXT, "include", HUMAN).model_copy(update={"blind": True})
    flow.store.append("decisions", blind)  # as the server records it (H8-4)
    with pytest.raises(TransitionError, match=r"\(b\)"):
        flow.approve(FULLTEXT, by=HUMAN)
    flow.store.append(
        "retrievals", Retrieval(paper_id="b", status="not_retrieved", reason="paywalled", by=HUMAN)
    )
    flow.approve(FULLTEXT, by=HUMAN)
    assert machine.current_checkpoint == "review"
    assert included_papers(flow.store) == ["a"]


def test_an_import_merge_counts_in_identification(systematic: ProjectStore) -> None:
    from literate.core.flow import PAPERS_MERGED
    from literate.core.prisma import IMPORT_RUN, identification

    store = systematic
    run = SearchRun(
        run_id="imp1",
        database="Scopus",
        query="llm",
        kind="import",
        file="s.ris",
        searched_on=date(2026, 12, 1),
        records_in_file=12,
    )
    store.write_search_run(run)
    merged = {IMPORT_RUN: "imp1", "added": 9, "duplicates": 3}
    store.append("events", Event(kind=PAPERS_MERGED, by=HUMAN, data=merged))
    store.append("events", Event(kind=PAPERS_MERGED, by=HUMAN, data=merged))  # a retry
    counts = identification(store)
    assert counts.records_from_databases == 12
    assert counts.duplicates_removed == 3
    assert [(d.database, d.plan_version, d.records) for d in counts.databases] == [
        ("Scopus", 0, 12)
    ]
    store.append("events", Event(kind=PAPERS_MERGED, by=HUMAN, data={"added": 1}))
    with pytest.raises(ValueError, match="neither a plan"):
        identification(store)


def test_fulltext_ignores_papers_no_longer_candidates(systematic: ProjectStore) -> None:
    store = systematic
    for paper in ("a", "b", "c"):
        store.append("decisions", _decision(paper, "filter", "include", HUMAN))
        store.append("decisions", _decision(paper, FULLTEXT, "include", HUMAN))
    entered = {"current_stage": FULLTEXT, "current_status": "not_started"}
    store.append("events", Event(kind="stage.approve", stage="filter", by=HUMAN, data=entered))
    store.update_meta(current_stage="review")
    assert included_papers(store) == ["a", "b", "c"]
    # a, excluded at title/abstract after a go-back; b, its report later marked not retrieved
    store.append("decisions", _decision("a", "filter", "exclude", HUMAN, criterion="E1"))
    store.append(
        "retrievals", Retrieval(paper_id="b", status="not_retrieved", reason="gone", by=HUMAN)
    )
    assert list(final_decisions(store, FULLTEXT)) == ["c"]
    assert included_papers(store) == ["c"]
    # back at title/abstract, the review goes on with that phase's inclusions
    store.update_meta(current_stage="filter")
    assert last_screening_stage(store) == "filter"
    assert included_papers(store) == ["b", "c"]


def test_checks_run_in_module_order_whichever_was_imported_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A later module's check registered first still runs after an earlier module's (#509)."""

    def later(store: object, by: str) -> str | None:
        return "later"

    def earlier(store: object, by: str) -> str | None:
        return "earlier"

    later.__module__ = gates.CHECK_MODULES[-1]
    earlier.__module__ = gates.CHECK_MODULES[0]
    monkeypatch.setitem(gates.APPROVAL_CHECKS, "project", [later, earlier])
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    assert gates.blocking_reason(store, "project", "dana") == "earlier"
