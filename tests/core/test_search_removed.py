"""Gathering is upload-only: the search and citation-searching steps were taken out (#973).

Approving ``gather.upload`` closes ``gather.search`` and ``gather.snowball`` as skipped, running
either is refused with :data:`~literate.core.flow.SEARCH_REMOVED`, and a project stored with
searches before then (``tests/fixtures/searched``) reads as before. The connectors' own switch,
``LITERATE_SEARCH``, still keeps Scoping's pilot searches off until #974 takes them out.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.connectors.base import (
    FACTORIES,
    SEARCH_ENV,
    SEARCH_OFF,
    ConnectorUnavailableError,
    available_connectors,
    connector_for,
    searching_enabled,
)
from literate.core.directions import directions_from_yaml
from literate.core.flow import (
    GATHER_SKIP_FAILED,
    GATHER_SKIPPED,
    SEARCH_REMOVED,
    ProjectFlow,
    require_searching,
)
from literate.core.machine import TransitionError
from literate.core.prisma import identification, prisma
from literate.core.queryplan import plan_from_yaml
from literate.core.snowball import draft_from_yaml
from literate.core.views import checkpoint_view
from literate.export.strategy import search_strategy, search_strategy_md
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.explore import explore_scoping
from tests.fixtures.searched_project import load_searched
from tests.stages.gather_helpers import HUMAN, SEEDS, to_filter, to_upload_review
from tests.stages.test_explore import _directions


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")


# ---- approving gather.upload skips the two steps ---------------------------------------------


@pytest.mark.parametrize("switch", ["on", None])
def test_approving_upload_skips_search_and_snowball(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch, switch: str | None
) -> None:
    # LITERATE_SEARCH=on no longer opens the steps: the skip is the only way through Gather
    if switch is None:
        monkeypatch.delenv(SEARCH_ENV, raising=False)
    else:
        monkeypatch.setenv(SEARCH_ENV, switch)
    to_filter(flow, SEEDS)  # ends with the person approving gather.upload
    machine = flow.machine
    assert (machine.current_checkpoint, machine.status) == ("filter", "not_started")
    events = flow.store.read("events")
    approvals = [e for e in events if e.kind == "stage.approve"]
    assert [(e.stage, e.by) for e in approvals[-3:]] == [
        ("gather.upload", HUMAN),
        ("gather.search", HUMAN),
        ("gather.snowball", HUMAN),
    ]
    skipped = [e for e in events if e.kind == GATHER_SKIPPED]
    assert [(e.stage, e.by, e.data["reason"]) for e in skipped] == [
        ("gather.search", HUMAN, SEARCH_REMOVED),
        ("gather.snowball", HUMAN, SEARCH_REMOVED),
    ]
    assert flow.store.list_papers() == sorted(p.id for p in SEEDS)


def test_the_reason_tells_the_person_what_to_do_instead() -> None:
    assert "taken out" in SEARCH_REMOVED and "query help" in SEARCH_REMOVED
    assert "import its export" in SEARCH_REMOVED


def test_an_empty_library_is_refused_at_the_approval(flow: ProjectFlow) -> None:
    to_upload_review(flow, [])  # submitted empty through the machine
    before = flow.store.read("events")
    with pytest.raises(TransitionError, match="the library is empty") as refused:
        flow.approve("gather.upload", by=HUMAN)
    assert SEARCH_REMOVED in str(refused.value)
    assert flow.store.read("events") == before  # nothing written
    assert (flow.machine.current_checkpoint, flow.machine.status) == (
        "gather.upload",
        "awaiting_review",
    )


def test_going_back_to_upload_and_approving_again_skips_again(flow: ProjectFlow) -> None:
    to_filter(flow, SEEDS)
    flow.go_back("gather.upload", "add a paper", by=HUMAN)
    flow.approve("gather.upload", by=HUMAN)
    assert flow.machine.current_checkpoint == "filter"
    assert len([e for e in flow.store.read("events") if e.kind == GATHER_SKIPPED]) == 4


def test_a_failed_skip_is_recorded_and_the_upload_approval_stands(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit = flow.machine.submit

    def broken(stage: str, summary: str = "", by: str = "agent") -> None:
        if stage == "gather.search":
            raise OSError("disk full")
        submit(stage, summary=summary, by=by)

    monkeypatch.setattr(flow.machine, "submit", broken)
    to_filter(flow, SEEDS)
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("gather.search", "drafting")
    events = flow.store.read("events")
    assert [e.stage for e in events if e.kind == "stage.approve"][-1] == "gather.upload"
    failed = [e for e in events if e.kind == GATHER_SKIP_FAILED]
    assert [(e.stage, e.by) for e in failed] == [("gather.search", HUMAN)]
    assert failed[0].data["error"] == "OSError: disk full"
    assert "gather.upload" in failed[0].data["recover"]
    assert not [e for e in events if e.kind == GATHER_SKIPPED]


# ---- running either step is refused -------------------------------------------------------------


@pytest.mark.parametrize("checkpoint", ["gather.search", "gather.snowball"])
def test_search_steps_are_refused_with_the_reason(checkpoint: str) -> None:
    with pytest.raises(TransitionError, match=f"cannot run {checkpoint}: searching the databases"):
        require_searching(checkpoint)


@pytest.mark.parametrize("checkpoint", ["scoping", "filter", "review", "synthesis"])
def test_other_steps_are_not_refused(checkpoint: str) -> None:
    require_searching(checkpoint)


@pytest.mark.parametrize("switch", ["on", None])
def test_the_project_status_says_there_is_no_searching(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch, switch: str | None
) -> None:
    from literate.api.projects import status_view

    if switch is None:
        monkeypatch.delenv(SEARCH_ENV, raising=False)
    assert status_view(flow.store)["search"] is False


# ---- a project stored with searches before #973 still reads -------------------------------------


def test_a_searched_project_loads_at_filter(tmp_path: Path) -> None:
    from literate.api.projects import status_view

    flow = load_searched(tmp_path)
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("filter", "not_started")
    status = status_view(flow.store)
    assert status["papers"] == 8 and status["failed_merges"] == []
    approvals = [e.stage for e in flow.store.read("events") if e.kind == "stage.approve"]
    assert approvals[-2:] == ["gather.search", "gather.snowball"]
    assert not [e for e in flow.store.read("events") if e.kind == GATHER_SKIPPED]


def test_its_documents_read(tmp_path: Path) -> None:
    flow = load_searched(tmp_path)
    plan = plan_from_yaml(flow.store.read_version("query_plan", 1))
    assert [q.database for q in plan.queries] == ["openalex", "arxiv"]
    assert [p.name for p in plan.perspectives] == ["Cognitive science", "Critiques of benchmarks"]
    draft = draft_from_yaml(flow.store.read_version("snowball", 1))
    assert len(draft.lookups) == 28
    search = checkpoint_view(flow.store, "gather.search").facts
    assert (search["document"], search["version"], search["queries_approved_by"]) == (
        "query_plan",
        1,
        "rosa",
    )
    assert [(r["database"], r["hits"]) for r in search["runs"]] == [("arxiv", 3), ("openalex", 3)]
    snowball = checkpoint_view(flow.store, "gather.snowball").facts
    assert snowball["document"] == "snowball" and snowball["records_from_citation_searching"] == 1


def test_its_prisma_counts_read(tmp_path: Path) -> None:
    flow = load_searched(tmp_path)
    counts = identification(flow.store)
    assert [(d.database, d.records, d.total, d.status) for d in counts.databases] == [
        ("openalex", 3, 287135, "ok"),
        ("arxiv", 3, 982, "ok"),
    ]
    assert (counts.records_from_databases, counts.records_from_uploads) == (6, 1)
    assert (counts.duplicates_removed, counts.records_after_duplicates_removed) == (2, 5)
    assert counts.records_from_citation_searching == 1
    assert prisma(flow.store).screening.awaiting == 8


def test_its_search_strategy_exports(tmp_path: Path) -> None:
    flow = load_searched(tmp_path)
    strategy = search_strategy(flow.store)
    (plan,) = strategy.plans
    assert (plan.queries_approved_by, plan.results_approved_by) == ("rosa", HUMAN)
    (found,) = strategy.citation_searches
    assert found.approved_by == HUMAN and found.added == 1
    md = search_strategy_md(strategy)
    assert '("large language model" OR LLM) AND "long context"' in md
    assert "Seed check: 3 known papers, recall 67%; missed: p-missed." in md


# ---- the connectors' switch, until #974 takes the connectors out --------------------------------


@pytest.mark.search_off
def test_no_connector_is_built_while_searching_is_off() -> None:
    assert not searching_enabled()
    for name in FACTORIES:
        with pytest.raises(ConnectorUnavailableError, match="switched off"):
            connector_for(name, env={"OPENALEX_EMAIL": "x@example.org"})
    ready, skipped = available_connectors()
    assert ready == {}
    assert skipped == dict.fromkeys(FACTORIES, SEARCH_OFF)


@pytest.mark.search_off
@pytest.mark.parametrize("value", ["", "off", "1", "true", "yes"])
def test_only_on_switches_searching_on(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(SEARCH_ENV, value)
    assert not searching_enabled()
    monkeypatch.setenv(SEARCH_ENV, " ON ")
    assert searching_enabled()


@pytest.mark.search_off
def test_explore_proposes_directions_without_pilots(flow: ProjectFlow) -> None:
    flow.approve("project", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_directions())], tracker)
    outcome = explore_scoping(flow, runtime, tracker, request="something on LLMs")
    assert outcome.ok
    saved = directions_from_yaml(flow.store.read_latest("directions")[1])  # type: ignore[index]
    assert len(saved.directions) == 3
    for direction in saved.directions:
        assert direction.pilot is not None
        assert direction.pilot.total is None
        assert direction.pilot.reason == SEARCH_OFF


# ---- an old project left awaiting review at a search step (review of #976, R1-2) -----------------


def _merged(flow: ProjectFlow, stage: str) -> list[dict[str, object]]:
    return [
        e.data for e in flow.store.read("events") if e.kind == "papers.merged" and e.stage == stage
    ]


def test_approving_an_old_projects_search_results_adds_them(tmp_path: Path) -> None:
    flow = load_searched(tmp_path, awaiting="gather.search")
    assert (flow.machine.current_checkpoint, flow.machine.status) == (
        "gather.search",
        "awaiting_review",
    )
    assert len(flow.store.list_papers()) == 3  # the seeds; the results are not merged yet
    flow.approve("gather.search", by=HUMAN)
    (merged,) = _merged(flow, "gather.search")
    assert (merged["added"], merged["duplicates"], merged["plan_version"]) == (4, 2, 1)
    assert len(flow.store.list_papers()) == 7
    # citation searching cannot run any more: it is closed as skipped, and screening is next
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("filter", "not_started")
    skipped = [e for e in flow.store.read("events") if e.kind == GATHER_SKIPPED]
    assert [e.stage for e in skipped] == ["gather.snowball"]


def test_approving_an_old_projects_snowball_adds_its_selection(tmp_path: Path) -> None:
    flow = load_searched(tmp_path, awaiting="gather.snowball")
    assert "openalex-W2257979135" not in flow.store.list_papers()
    flow.approve("gather.snowball", by=HUMAN)
    (merged,) = _merged(flow, "gather.snowball")
    assert (merged["added"], merged["snowball_version"]) == (1, 1)
    paper = flow.store.read_paper("openalex-W2257979135")
    assert paper.found_via == "snowball"
    assert flow.machine.current_checkpoint == "filter"


def test_a_plan_never_approved_cannot_be_approved(tmp_path: Path) -> None:
    flow = load_searched(tmp_path, awaiting="gather.search")
    plan = flow.store.read_latest("query_plan")
    assert plan is not None
    flow.store.write_version("query_plan", plan[1])  # v2: its queries were never approved
    with pytest.raises(TransitionError, match="never approved.*go back to gather.upload"):
        flow.approve("gather.search", by=HUMAN)
    assert len(flow.store.list_papers()) == 3


def test_a_plan_that_never_ran_cannot_be_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core import flow as flow_module

    flow = load_searched(tmp_path, awaiting="gather.search")
    monkeypatch.setattr(flow_module, "full_runs", lambda *_: [])
    with pytest.raises(TransitionError, match="never ran.*go back to gather.upload"):
        flow.approve("gather.search", by=HUMAN)


def test_a_failed_merge_is_recorded_and_a_retry_counts_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = load_searched(tmp_path, awaiting="gather.search")
    store = flow.store
    real = type(store).write_paper
    seeds = set(store.list_papers())
    calls = {"new": 0}

    def flaky(self: object, paper: object) -> None:
        if getattr(paper, "id", None) not in seeds:
            calls["new"] += 1
            if calls["new"] == 3:  # two new papers written, then the third fails
                raise OSError("disk full")
        real(self, paper)  # type: ignore[arg-type]

    monkeypatch.setattr(type(store), "write_paper", flaky)
    flow.approve("gather.search", by=HUMAN)  # the approval stands
    (failed,) = [e for e in store.read("events") if e.kind == "papers.failed"]
    assert "disk full" in failed.data["error"] and len(failed.data["written"]) == 2
    assert flow.pending_merges() == [("plan_version", 1)]
    monkeypatch.setattr(type(store), "write_paper", real)
    assert flow.retry_merges(HUMAN) == [("plan_version", 1, True)]
    (merged,) = _merged(flow, "gather.search")
    assert (merged["added"], merged["duplicates"]) == (4, 2)  # the two written count as new
    assert len(store.list_papers()) == 7
