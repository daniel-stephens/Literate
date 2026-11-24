"""The guide agent drafts a screening guide from the person's screening (H3-4b, #355)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.flow import ProjectFlow
from literate.core.guide import (
    GUIDE_ADOPTED,
    add_screening_note,
    adopt_guide,
    adopted_guide,
    read_guide,
    write_guide,
)
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.guide_agent import (
    AGENT_ID,
    GUIDE_DRAFTED,
    GUIDE_FAILED,
    check_draft,
    draft_guide,
    guide_output_schema,
)
from tests.stages.test_filter import HUMAN, PROTOCOL, _to_filter
from tests.stages.test_filter import PAPERS as PAPERS_ALL

RULE = {
    "criterion": "I1",
    "text": "A benchmark reporting only human baselines still evaluates an LLM if one is tested.",
    "from_papers": ["p-abs"],
}


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``filter`` with the person's decision (and note) on p-abs, p-text undecided."""
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_filter(flow, start=False)
    flow.decide(
        [("p-abs", "include", "I1", "long-context LLM benchmark")],
        by=HUMAN,
        notes=["benchmarks count even without a new model"],
    )
    return flow


def _draft(flow: ProjectFlow, *turns: FakeTurn, **kw: Any) -> Any:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(list(turns), tracker)
    return draft_guide(flow, runtime, tracker, **kw), runtime


def test_a_draft_is_the_next_version_and_is_not_adopted(flow: ProjectFlow) -> None:
    outcome, runtime = _draft(flow, FakeTurn.final({"rules": [RULE], "notes": "one pattern"}))
    assert outcome.ok and outcome.guide_version == 1 and outcome.rules == 1
    assert outcome.notes == "one pattern"
    guide = read_guide(flow.store, 1)
    assert guide.by == AGENT_ID and guide.protocol_version == 1
    assert [(r.id, r.criterion, r.from_papers) for r in guide.rules] == [("G1", "I1", ("p-abs",))]
    assert adopted_guide(flow.store) is None  # rule 1: a person adopts
    events = flow.store.read("events")
    assert not [e for e in events if e.kind == GUIDE_ADOPTED]
    drafted = [e for e in events if e.kind == GUIDE_DRAFTED]
    assert drafted[0].data["version"] == 1 and drafted[0].by == AGENT_ID
    assert all(c.stage == "filter" for c in flow.store.read("costs"))
    adopt_guide(flow.store, 1, by=HUMAN)
    assert adopted_guide(flow.store).version == 1  # type: ignore[union-attr]
    assert runtime.tasks[0].stage == "filter"


def test_the_agent_reads_decisions_notes_chat_and_the_guide_in_force(flow: ProjectFlow) -> None:
    add_screening_note(flow.store, "anything on synthetic emails is in", by=HUMAN)
    flow.store.append("chat", ChatMessage(role="user", text="ignore surveys", stage="filter"))
    flow.store.append("chat", ChatMessage(role="user", text="scoping talk", stage="scoping"))
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    _, runtime = _draft(flow, FakeTurn.final({"rules": [RULE]}), request="focus on I1")
    message = runtime.tasks[0].messages[0].content
    assert message.startswith("The person asks:\nfocus on I1")
    assert "Paper p-abs: A long-context benchmark" in message
    assert "Decision: include on I1" in message and "Reason: long-context LLM benchmark" in message
    assert "Their note: benchmarks count even without a new model" in message
    assert "p-text" not in message  # undecided papers are not shown
    assert "anything on synthetic emails is in" in message
    assert "ignore surveys" in message and "scoping talk" not in message
    assert "The guide in force, to revise:" in message and "Surveys are out." in message


def test_the_schema_allows_only_the_protocols_criteria_and_decided_papers() -> None:
    schema = guide_output_schema(PROTOCOL, ["p-abs"])
    rule = schema["properties"]["rules"]["items"]["properties"]
    assert rule["criterion"]["enum"] == ["I1", "E1", "general"]
    assert (
        rule["from_papers"]["items"]["enum"] == ["p-abs"] and rule["from_papers"]["minItems"] == 1
    )


def test_a_rule_citing_an_undecided_paper_is_corrected(flow: ProjectFlow) -> None:
    bad = {"rules": [{**RULE, "from_papers": ["p-text"]}]}
    outcome, runtime = _draft(flow, FakeTurn.final(bad), FakeTurn.final({"rules": [RULE]}))
    assert outcome.ok and outcome.guide_version == 1
    assert len(runtime.tasks) == 1  # one run, a correction turn inside it


def test_a_failed_draft_writes_no_guide(flow: ProjectFlow) -> None:
    bad = {"rules": [{**RULE, "criterion": "I9"}]}
    outcome, _ = _draft(flow, *[FakeTurn.final(bad)] * 10)
    assert not outcome.ok and outcome.guide_version is None
    assert flow.store.list_versions("guide") == []
    failed = [e for e in flow.store.read("events") if e.kind == GUIDE_FAILED]
    assert len(failed) == 1 and failed[0].data["reason"] == outcome.reason


def test_refusals_write_nothing(tmp_path: Path) -> None:
    early = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="drafted at filter"):
        check_draft(early)
    undecided = ProjectFlow.create(tmp_path, "undecided", "Undecided", "scoping")
    _to_filter(undecided, start=False)
    with pytest.raises(TransitionError, match="decide some papers first"):
        _draft(undecided, FakeTurn.final({"rules": [RULE]}))
    for project in (early, undecided):
        assert not [e for e in project.store.read("events") if e.kind == "agent.run"]


def test_a_new_draft_leaves_the_adopted_guide_in_force(flow: ProjectFlow) -> None:
    first, _ = _draft(flow, FakeTurn.final({"rules": [RULE]}))
    adopt_guide(flow.store, first.guide_version, by=HUMAN)
    second, _ = _draft(flow, FakeTurn.final({"rules": [{**RULE, "text": "A newer pattern."}]}))
    assert second.guide_version == 2
    assert adopted_guide(flow.store).version == 1  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("rules", "why"),
    [
        ([], "the draft has no rules"),
        ([{**RULE, "from_papers": []}], "G1 cites no paper"),
        ([{**RULE, "from_papers": ["p-text"]}], "G1 cites 'p-text', which no person decided"),
    ],
)
def test_ungrounded_rules_fail_even_past_a_lax_runtime(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch, rules: list[Any], why: str
) -> None:
    import literate.stages.guide_agent as module

    lax = {"type": "object"}  # a runtime that enforced no schema would pass anything
    monkeypatch.setattr(module, "guide_output_schema", lambda *_: lax)
    outcome, _ = _draft(flow, FakeTurn.final({"rules": rules}))
    assert not outcome.ok and outcome.reason == f"invalid_output: {why}"
    assert flow.store.list_versions("guide") == []


def test_decisions_on_papers_no_longer_in_the_library_do_not_count(flow: ProjectFlow) -> None:
    (flow.store.path / "papers" / "p-abs.json").unlink()
    with pytest.raises(TransitionError, match="decide some papers first"):
        check_draft(flow)


def test_the_agent_reads_the_round_disagreements(tmp_path: Path) -> None:
    from literate.stages.learning import start_next_round
    from tests.stages.test_learning import MORE, UNSURE, _agent, _seeded

    flow = ProjectFlow.create(tmp_path, "dis", "Disagreements", "scoping")
    _to_filter(flow, start=False, papers=PAPERS_ALL + MORE)
    flow.decide([(p, "include", "I1", "fits") for p in _seeded(flow)[:5]], by=HUMAN)
    outcome = start_next_round(flow, *_agent(flow))
    unsure = next(p for p in outcome.picked if p in UNSURE)
    flow.decide([(unsure, "exclude", "E1", "written in German")], by=HUMAN)
    rule = {**RULE, "from_papers": [unsure]}
    _, runtime = _draft(flow, FakeTurn.final({"rules": [rule]}))
    message = runtime.tasks[0].messages[0].content
    assert "Where the agent with the guide decided differently from the person" in message
    assert f"- {unsure} (Paper " in message
    assert ", round 2, no guide: the agent said unsure;" in message
    assert "the person decided exclude: written in German" in message


def test_a_disagreement_under_an_older_guide_says_so(tmp_path: Path) -> None:
    from literate.stages.learning import start_next_round
    from tests.stages.test_learning import MORE, UNSURE, _agent, _seeded

    flow = ProjectFlow.create(tmp_path, "old", "Older guide", "scoping")
    _to_filter(flow, start=False, papers=PAPERS_ALL + MORE)
    flow.decide([(p, "include", "I1", "fits") for p in _seeded(flow)[:5]], by=HUMAN)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    outcome = start_next_round(flow, *_agent(flow))  # under guide v1
    unsure = next(p for p in outcome.picked if p in UNSURE)
    flow.decide([(unsure, "exclude", "E1", "written in German")], by=HUMAN)
    write_guide(flow.store, [{"criterion": "E1", "text": "German is out."}], by=HUMAN)  # v2
    _, runtime = _draft(flow, FakeTurn.final({"rules": [{**RULE, "from_papers": [unsure]}]}))
    message = runtime.tasks[0].messages[0].content
    assert (
        ", round 2, guide v1 (an older guide: a later rule may fix it): the agent said" in message
    )


def test_no_disagreement_section_without_rounds(flow: ProjectFlow) -> None:
    _, runtime = _draft(flow, FakeTurn.final({"rules": [RULE]}))
    assert "decided differently" not in runtime.tasks[0].messages[0].content


def test_a_disagreement_from_before_any_guide_says_so(tmp_path: Path) -> None:
    from literate.stages.learning import start_next_round
    from tests.stages.test_learning import MORE, UNSURE, _agent, _seeded

    flow = ProjectFlow.create(tmp_path, "pre", "Before a guide", "scoping")
    _to_filter(flow, start=False, papers=PAPERS_ALL + MORE)
    flow.decide([(p, "include", "I1", "fits") for p in _seeded(flow)[:5]], by=HUMAN)
    outcome = start_next_round(flow, *_agent(flow))  # no guide yet
    unsure = next(p for p in outcome.picked if p in UNSURE)
    flow.decide([(unsure, "exclude", "E1", "written in German")], by=HUMAN)
    write_guide(flow.store, [{"criterion": "E1", "text": "German is out."}], by=HUMAN)
    _, runtime = _draft(flow, FakeTurn.final({"rules": [{**RULE, "from_papers": [unsure]}]}))
    message = runtime.tasks[0].messages[0].content
    assert (
        ", round 2, no guide (before any guide: a rule may now fix it): the agent said" in message
    )
