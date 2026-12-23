"""A change of the model behind a requested name, read from the cost log (H13-12)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from literate.core.model_changes import model_change_facts, model_change_lines, model_changes
from literate.core.models import CostRecord

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
OLD, NEW = "gpt-4o-mini-2024-07-18", "gpt-4o-mini-2026-01-01"


def _call(
    model: str,
    *,
    name: str | None = "gpt-4o-mini",
    runtime: str = "openai",
    stage: str = "filter",
    day: int = 0,
) -> CostRecord:
    return CostRecord(
        runtime=runtime,
        model=model,
        requested_model=name,
        tokens_in=10,
        tokens_out=5,
        usd=0.001,
        stage=stage,
        prompt_hash="h",
        time=START + timedelta(days=day),
    )


def test_one_model_all_the_way_is_no_change() -> None:
    assert model_changes([]) == []
    assert model_changes([_call(OLD), _call(OLD, stage="review"), _call(OLD)]) == []


def test_a_name_that_moves_to_another_model_is_a_change_with_where_and_when() -> None:
    costs = [
        _call(OLD),
        _call(OLD),
        _call(OLD, stage="review", day=1),
        _call(NEW, stage="review", day=2),
    ]
    [change] = model_changes(costs)
    assert (change.runtime, change.name) == ("openai", "gpt-4o-mini")
    assert (change.before, change.after) == (OLD, NEW)
    assert change.stage == "review" and change.time == START + timedelta(days=2)
    assert change.calls_before == 3
    assert change.message == (
        f"The model behind `gpt-4o-mini` (openai) changed from `{OLD}` to `{NEW}` on 2026-12-03, "
        "during review, after 3 calls. Work done before and after comes from different models."
    )


def test_each_move_is_a_change_and_counts_the_calls_since_the_one_before() -> None:
    costs = [_call(OLD), _call(NEW, day=1), _call(NEW, day=1), _call(OLD, day=2)]
    first, back = model_changes(costs)
    assert (first.before, first.after, first.calls_before) == (OLD, NEW, 1)
    assert (back.before, back.after, back.calls_before) == (NEW, OLD, 2)  # going back counts too
    assert "after 1 call." in first.message


def test_names_and_runtimes_are_followed_apart() -> None:
    costs = [
        _call(OLD),
        _call("gpt-4o-2024-08-06", name="gpt-4o"),  # another name: not a change of the first
        _call("claude-x-1", name="claude-x", runtime="anthropic"),
        _call(OLD),
        _call("gpt-4o-2026-02-02", name="gpt-4o", stage="synthesis"),
        _call("gpt-4o-mini-2024-07-18", name="gpt-4o-mini", runtime="local"),  # another runtime
    ]
    [change] = model_changes(costs)
    assert (change.name, change.before, change.after) == (
        "gpt-4o",
        "gpt-4o-2024-08-06",
        "gpt-4o-2026-02-02",
    )
    assert change.calls_before == 1 and change.stage == "synthesis"


def test_choosing_another_model_by_name_is_not_a_change() -> None:
    # a person switched from gpt-4o-mini to gpt-4o: a decision, with both names in the log
    costs = [_call(OLD), _call("gpt-4o-2024-08-06", name="gpt-4o"), _call(OLD)]
    assert model_changes(costs) == []


def test_records_without_the_requested_name_are_left_out() -> None:
    # records from before H13-12, and runtimes that report no model of their own
    costs = [
        _call(OLD, name=None),
        _call(NEW, name=None),
        _call("fake-1", name=None, runtime="fake"),
    ]
    assert model_changes(costs) == []
    # and they neither start nor break a run of calls that do have it
    costs = [_call(OLD), _call("other", name=None), _call(OLD), _call(NEW)]
    assert [c.calls_before for c in model_changes(costs)] == [2]


def test_a_change_with_no_stage_says_no_stage() -> None:
    costs = [_call(OLD), CostRecord(**{**_call(NEW).model_dump(), "stage": None})]
    [change] = model_changes(costs)
    assert ", during" not in change.message and "on 2026-12-01, after 1 call." in change.message


def test_a_person_is_shown_the_latest_few_changes_and_a_count_of_the_rest() -> None:
    # a provider moving a name step by step answers with the old and new model in turn
    flips = [_call(OLD if i % 2 == 0 else NEW, day=i) for i in range(6)]
    changes = model_changes(flips)
    assert len(changes) == 5
    assert model_change_lines(changes[:3]) == [c.message for c in changes[:3]]  # all of three
    lines = model_change_lines(changes)
    assert lines[0] == "2 earlier changes are listed by `literate status --json` and in methods.md."
    assert lines[1:] == [c.message for c in changes[-3:]]
    assert model_change_lines(changes[:4])[0].startswith("1 earlier change is listed")
    assert len(model_change_facts(flips)) == 5  # the JSON has them all


def test_the_facts_are_json_with_the_message() -> None:
    [fact] = model_change_facts([_call(OLD), _call(NEW, day=3)])
    assert fact == {
        "runtime": "openai",
        "name": "gpt-4o-mini",
        "before": OLD,
        "after": NEW,
        "time": "2026-12-04T09:00:00Z",
        "stage": "filter",
        "calls_before": 1,
        "message": fact["message"],
    }
    assert str(fact["message"]).startswith("The model behind `gpt-4o-mini`")
