"""A person's screening answer that un-stops a study's appraisal (issue #443, H8-15): the
remaining criteria need a person, and approval waits for them."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from literate.core.appraisal import (
    UNSTOPPED,
    Gap,
    Run,
    appraisal_gate,
    confirm,
    confirm_study,
    current,
    needs_person,
    override,
    project_tool,
    record_gaps,
    runs,
    unstopped,
)
from literate.core.appraisal_tools import load_tool
from literate.core.flow import ProjectFlow
from literate.core.models import Appraisal
from tests.stages.test_appraisal import HUMAN, PAGES, _output, _run, at_appraisal

CRITERIA = [str(n) for n in range(4, 12)]


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return at_appraisal(tmp_path)


def stopped(study: str, turn: int) -> dict[str, Any]:
    """s1 is not research (item 1 "no"), which stops its appraisal at screening."""
    if study == "s1":
        return _output(study, **{"1": {"answer": "no", "reason": "a lessons-learned report"}})
    return _output(study)


def _overturn(flow: ProjectFlow) -> None:
    """The person answers item 1 "yes" for s1, with a quote, and confirms the rest of c."""
    _run(flow, stopped)
    confirm_study(flow.store, "c", by=HUMAN)
    confirm(flow.store, "s1", "2", by=HUMAN)
    confirm(flow.store, "s1", "3", by=HUMAN)
    override(
        flow.store,
        "s1",
        "1",
        judgement="yes",
        reason="an empirical study",
        quote=PAGES["a"][0].text[:40],
        paper_id="a",
        page=1,
        by=HUMAN,
    )


def test_a_stopped_study_needs_no_criteria_until_a_person_unstops_it(flow: ProjectFlow) -> None:
    _run(flow, stopped)
    tool = project_tool(flow.store)
    assert sorted(current(flow.store, tool)["s1"]) == ["1", "2", "3"]
    assert needs_person(flow.store, tool)["s1"] == []
    confirm_study(flow.store, "s1", by=HUMAN)
    confirm_study(flow.store, "c", by=HUMAN)
    assert appraisal_gate(flow.store, HUMAN) is None  # the agent's stop, confirmed, holds


def test_an_overturned_screening_item_lists_the_criteria_and_holds_approval(
    flow: ProjectFlow,
) -> None:
    _overturn(flow)
    tool = project_tool(flow.store)
    left = needs_person(flow.store, tool)["s1"]
    assert [g.item_id for g in left] == CRITERIA
    assert {g.reason for g in left} == {UNSTOPPED}
    refusal = appraisal_gate(flow.store, HUMAN) or ""
    assert "8 judgements" in refusal and "s1 4 (not judged by the agent)" in refusal
    for item in CRITERIA[:-1]:
        override(flow.store, "s1", item, judgement="no", reason="not reported", by=HUMAN)
    assert [g.item_id for g in needs_person(flow.store, tool)["s1"]] == ["11"]
    assert "1 judgements" in (appraisal_gate(flow.store, HUMAN) or "")
    override(flow.store, "s1", "11", judgement="no", reason="not discussed", by=HUMAN)
    assert needs_person(flow.store, tool)["s1"] == []
    assert current(flow.store, tool)["s1"]["11"].by == HUMAN
    assert appraisal_gate(flow.store, HUMAN) is None
    flow.approve("appraisal", by=HUMAN)


def test_stopping_again_drops_the_criteria(flow: ProjectFlow) -> None:
    _overturn(flow)
    override(flow.store, "s1", "1", judgement="no", reason="opinion after all", by=HUMAN)
    tool = project_tool(flow.store)
    assert needs_person(flow.store, tool)["s1"] == []
    assert appraisal_gate(flow.store, HUMAN) is None


def _record(item: str, judgement: str, category: str | None = None) -> Appraisal:
    return Appraisal(
        id=f"r:{item}",
        study_id="s",
        paper_id="p",
        tool="mmat-2018",
        tool_version="1",
        category=category,
        item_id=item,
        judgement=judgement,
        reason="r",
        by=HUMAN,
        protocol_version=0,
    )


def test_a_tool_with_categories_unstops_the_runs_categories() -> None:
    mmat = load_tool("mmat-2018")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    items = {"S1": _record("S1", "yes"), "S2": _record("S2", "yes")}
    run = Run("r", start, {}, ("qualitative",))
    gaps = unstopped(mmat, run, items).gaps
    assert list(gaps) == ["1.1", "1.2", "1.3", "1.4", "1.5"]
    assert gaps["1.1"] == Gap("1.1", "qualitative", UNSTOPPED)
    still = {**items, "S2": _record("S2", "no")}
    assert unstopped(mmat, run, still) == run
    unknown = unstopped(mmat, Run("r", start, {}), items)
    assert unknown.gaps == {} and "send appraisal back" in (unknown.stuck or "")
    judged = {**items, "1.1": _record("1.1", "yes", "qualitative")}
    assert list(unstopped(mmat, Run("r", start, {}), judged).gaps) == ["1.2", "1.3", "1.4", "1.5"]


def test_a_runs_event_records_its_categories(flow: ProjectFlow) -> None:
    mmat = load_tool("mmat-2018")
    record_gaps(flow.store, mmat, "s1", "r1", [], ["qualitative"], reports=["a", "b"])
    assert runs(flow.store, mmat)["s1"].categories == ("qualitative",)
