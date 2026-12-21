"""Gathering is upload-only while searching is switched off (H2-16a, #345)."""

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
from literate.core.flow import GATHER_SKIP_FAILED, GATHER_SKIPPED, ProjectFlow, require_searching
from literate.core.machine import TransitionError
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.explore import explore_scoping
from literate.stages.search import prepare_plan_edit
from tests.stages.test_explore import _directions
from tests.stages.test_search import HUMAN, SEEDS, _to_gather_search


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")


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


def test_connectors_build_while_searching_is_on() -> None:
    connector = connector_for("arxiv")
    try:
        assert connector.name == "arxiv"
    finally:
        connector.close()


@pytest.mark.search_off
def test_approving_upload_skips_search_and_snowball(flow: ProjectFlow) -> None:
    _to_gather_search(flow, SEEDS)  # ends with the person approving gather.upload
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
        ("gather.search", HUMAN, SEARCH_OFF),
        ("gather.snowball", HUMAN, SEARCH_OFF),
    ]
    assert flow.store.list_papers() == sorted(p.id for p in SEEDS)


@pytest.mark.search_off
def test_going_back_to_upload_and_approving_again_skips_again(flow: ProjectFlow) -> None:
    _to_gather_search(flow, SEEDS)
    flow.go_back("gather.upload", "add a paper", by=HUMAN)
    flow.approve("gather.upload", by=HUMAN)
    assert flow.machine.current_checkpoint == "filter"
    assert len([e for e in flow.store.read("events") if e.kind == GATHER_SKIPPED]) == 4


def test_approving_upload_goes_to_search_while_searching_is_on(flow: ProjectFlow) -> None:
    _to_gather_search(flow, SEEDS)
    assert (flow.machine.current_checkpoint, flow.machine.status) == (
        "gather.search",
        "not_started",
    )
    assert not [e for e in flow.store.read("events") if e.kind == GATHER_SKIPPED]


@pytest.mark.search_off
@pytest.mark.parametrize("checkpoint", ["gather.search", "gather.snowball"])
def test_search_steps_are_refused_while_off(checkpoint: str) -> None:
    with pytest.raises(TransitionError, match=f"cannot run {checkpoint}: searching is switched"):
        require_searching(checkpoint)


@pytest.mark.search_off
@pytest.mark.parametrize("checkpoint", ["scoping", "filter", "review", "synthesis"])
def test_other_steps_are_not_refused(checkpoint: str) -> None:
    require_searching(checkpoint)


@pytest.mark.search_off
def test_approve_queries_is_refused_while_off(flow: ProjectFlow) -> None:
    with pytest.raises(TransitionError, match="switched off"):
        flow.approve_queries(by=HUMAN)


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


@pytest.mark.search_off
def test_a_failed_skip_is_recorded_and_the_upload_approval_stands(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit = flow.machine.submit

    def broken(stage: str, summary: str = "", by: str = "agent") -> None:
        if stage == "gather.search":
            raise OSError("disk full")
        submit(stage, summary=summary, by=by)

    monkeypatch.setattr(flow.machine, "submit", broken)
    _to_gather_search(flow, SEEDS)
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("gather.search", "drafting")
    events = flow.store.read("events")
    assert [e.stage for e in events if e.kind == "stage.approve"][-1] == "gather.upload"
    failed = [e for e in events if e.kind == GATHER_SKIP_FAILED]
    assert [(e.stage, e.by) for e in failed] == [("gather.search", HUMAN)]
    assert failed[0].data["error"] == "OSError: disk full"
    assert "gather.upload" in failed[0].data["recover"]
    assert not [e for e in events if e.kind == GATHER_SKIPPED]


@pytest.mark.search_off
def test_editing_queries_is_refused_while_off(flow: ProjectFlow) -> None:
    with pytest.raises(TransitionError, match="switched off"):
        prepare_plan_edit(flow, {"arxiv": "llm"}, HUMAN)


@pytest.mark.search_off
def test_the_project_status_says_searching_is_off(flow: ProjectFlow) -> None:
    from literate.api.projects import status_view

    assert status_view(flow.store)["search"] is False


def test_the_project_status_says_searching_is_on(flow: ProjectFlow) -> None:
    from literate.api.projects import status_view

    assert status_view(flow.store)["search"] is True
