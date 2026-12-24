"""The measured miss rate (H13-9a, #594): the sample, the count of misses and the estimates."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.calibration import calibration_sample
from literate.core.decisions import FILTER, DecisionError, latest_agent_decisions
from literate.core.flow import ProjectFlow
from literate.core.holdout import pending_check
from literate.core.machine import TransitionError
from literate.core.miss_rate import (
    MISS_RATE_STARTED,
    MissRateError,
    agent_alone_excludes,
    miss_rate,
    start_check,
    wilson,
)
from literate.export.methods import methods
from tests.core.test_calibration import _agent, _flow
from tests.core.test_dual import FIXTURE, agent_screens, project
from tests.stages.test_filter import HUMAN


def _screened(
    tmp_path: Path, slug: str = "demo", papers: int = 60, includes: int = 10
) -> ProjectFlow:
    """The agent has decided every paper: the first ``includes`` in, the rest out."""
    flow = _flow(tmp_path, slug=slug, papers=papers)
    for n in range(papers):
        _agent(flow, f"p-{n:02d}", "include" if n < includes else "exclude")
    return flow


def test_wilson_interval_against_known_values() -> None:
    low, high = wilson(0, 30)
    assert low == 0.0 and high == pytest.approx(0.1135, abs=5e-4)  # 0 of 30: up to 11%
    low, high = wilson(3, 30)
    assert (low, high) == (pytest.approx(0.0346, abs=5e-4), pytest.approx(0.2562, abs=5e-4))
    low, high = wilson(10, 10)
    assert low == pytest.approx(0.7225, abs=5e-4) and high == 1.0


def test_the_sample_is_seeded_and_drawn_only_from_the_agents_own_excludes(tmp_path: Path) -> None:
    flow = _screened(tmp_path / "a")
    # a person already decided two of the agent's excludes: they are not the agent's alone
    flow.decide([("p-10", "exclude", "I1", "agreed"), ("p-11", "include", "I1", "fits")], by=HUMAN)
    population = agent_alone_excludes(flow.store)
    assert len(population) == 48 and "p-10" not in population and "p-05" not in population
    check = start_check(flow.store, HUMAN)
    assert len(check.sample) == 30 and set(check.sample) <= set(population)
    assert list(check.sample) != sorted(check.sample)  # a shuffle, not the first thirty
    assert (check.population, check.by, check.checked, check.rate) == (48, HUMAN, (), None)
    assert check.recall is None and not check.complete and check.remaining == check.sample
    (event,) = [e for e in flow.store.read("events") if e.kind == MISS_RATE_STARTED]
    assert event.by == HUMAN and event.data["papers"] == list(check.sample)
    assert event.data["population"] == 48 and event.data["seed"] == "demo:miss-rate-v1:1"

    same = _screened(tmp_path / "b")
    same.decide([("p-10", "exclude", "I1", "agreed"), ("p-11", "include", "I1", "fits")], by=HUMAN)
    assert start_check(same.store, HUMAN).sample == check.sample  # the same state, the same draw
    other = _screened(tmp_path / "c", slug="other")
    assert start_check(other.store, HUMAN, size=30).sample != check.sample
    small = _screened(tmp_path / "d", papers=14)
    assert len(start_check(small.store, HUMAN, size=3).sample) == 3
    assert len(start_check(_screened(tmp_path / "e", papers=14).store, HUMAN).sample) == 4  # all


def test_misses_are_counted_from_decisions_made_after_the_start(tmp_path: Path) -> None:
    flow = _screened(tmp_path)
    assert miss_rate(flow.store) is None
    check = start_check(flow.store, HUMAN, size=30)
    sample = list(check.sample)
    rows = [(p, "exclude", "I1", "rightly out") for p in sample[:27]]
    rows += [(sample[27], "include", "I1", "fits"), (sample[28], "unsure", "I1", "maybe")]
    flow.decide(rows, by=HUMAN)
    check = miss_rate(flow.store)
    assert check is not None and len(check.checked) == 29 and check.remaining == (sample[29],)
    assert check.misses == (sample[27], sample[28])  # an unsure is not an exclude
    assert check.checkers == (HUMAN,) and not check.complete
    # 2 of 29; 21 agent excludes still unchecked; 11 included (10 and the found include), and
    # the paper marked unsure is found too, though not included
    assert (check.unchecked_excludes, check.included, check.found_unsure) == (21, 11, 1)
    assert check.rate == pytest.approx(2 / 29)
    low, high = wilson(2, 29)
    assert (check.rate_low, check.rate_high) == (pytest.approx(low), pytest.approx(high))
    assert check.recall == pytest.approx(12 / (12 + 21 * 2 / 29))
    assert check.recall_low == pytest.approx(12 / (12 + 21 * high))  # more missed, lower recall
    assert check.recall_high == pytest.approx(12 / (12 + 21 * low))
    assert check.recall_low < check.recall < check.recall_high

    with pytest.raises(TransitionError, match="still has 1 papers to decide"):
        start_check(flow.store, HUMAN)
    flow.decide([(sample[29], "exclude", "I1", "rightly out")], by=HUMAN)
    assert miss_rate(flow.store).complete  # type: ignore[union-attr]
    # a further sample is drawn from what is left and pooled with the first: nothing found
    # earlier drops out of the count
    pooled = start_check(flow.store, HUMAN, size=5)
    assert pooled.draws == 2 and pooled.sample[:30] == tuple(sample)
    assert len(pooled.sample) == 35 == len(set(pooled.sample)) and pooled.population == 50
    assert len(pooled.checked) == 30 and len(pooled.misses) == 2 and not pooled.complete
    flow.decide([(p, "exclude", "I1", "rightly out") for p in pooled.remaining], by=HUMAN)
    pooled = miss_rate(flow.store)
    assert pooled is not None and pooled.complete
    assert pooled.rate == pytest.approx(2 / 35) and pooled.unchecked_excludes == 15
    text, numbers = methods(flow.store)
    assert numbers["miss_rate.sample"] == "35" and numbers["miss_rate.misses"] == "2"
    assert "(seeded, in 2 draws that are pooled here)" in text
    assert "(1 of them marked unsure, counted as found)" in text


def test_a_send_back_or_new_criteria_starts_the_check_afresh(tmp_path: Path) -> None:
    from literate.core.models import Event

    flow = _screened(tmp_path)
    check = start_check(flow.store, HUMAN, size=5)
    flow.decide([(p, "include", "I1", "fits") for p in check.sample], by=HUMAN)
    assert miss_rate(flow.store).rate == 1.0  # type: ignore[union-attr]
    # the agent's screening is sent back: what was measured on it says nothing about the next
    flow.store.append("events", Event(kind="stage.send_back", stage="filter", by=HUMAN, data={}))
    assert miss_rate(flow.store) is None
    assert (
        "no sample of the records the agent excluded in the current screening was checked"
        in methods(flow.store)[0]
    )
    with pytest.raises(TransitionError, match="nothing to check"):
        start_check(flow.store, HUMAN)  # the agent has not screened again yet
    for n in range(60):  # it screens again, as before
        _agent(flow, f"p-{n:02d}", "include" if n < 10 else "exclude")
    assert miss_rate(flow.store) is None
    again = start_check(flow.store, HUMAN, size=5)  # not blocked by the old check
    assert again.draws == 1 and again.checked == () and again.population == 45
    assert not set(again.sample) & set(check.sample)  # those have a person's decision now

    seeds = [e.data["seed"] for e in flow.store.read("events") if e.kind == MISS_RATE_STARTED]
    assert seeds == ["demo:miss-rate-v1:1", "demo:miss-rate-v1:2"]  # never the same order twice

    # a re-screen with a new guide: the agent decides its own excludes again, no send-back
    rescreened = _screened(tmp_path / "rescreened")
    drawn = start_check(rescreened.store, HUMAN, size=5)
    rescreened.decide([(p, "include", "I1", "fits") for p in drawn.sample[:4]], by=HUMAN)
    assert miss_rate(rescreened.store).rate == 1.0  # type: ignore[union-attr]
    for n in range(10, 60):
        if f"p-{n:02d}" not in drawn.sample[:4]:  # papers a person decided are not re-screened
            _agent(rescreened, f"p-{n:02d}", "exclude")
    assert miss_rate(rescreened.store) is None  # measured on the earlier guide's excludes
    text = methods(rescreened.store)[0]
    assert "no sample of the records the agent excluded in the current screening" in text
    assert "(1 earlier sample checked a screening the agent has since redone" in text
    fresh = start_check(rescreened.store, HUMAN, size=5)  # not blocked by the undecided paper
    assert fresh.draws == 1 and fresh.population == 46 and fresh.checked == ()

    other = _screened(tmp_path / "amended")
    first = start_check(other.store, HUMAN, size=5)
    other.store.update_meta(protocol_version=2)  # other criteria: the decisions stop counting
    assert miss_rate(other.store) is None  # and so does the sample drawn for them
    assert first.sample  # (the event stays in the log)


def test_no_misses_and_every_exclude_checked(tmp_path: Path) -> None:
    flow = _screened(tmp_path, papers=40)
    check = start_check(flow.store, HUMAN, size=30)
    flow.decide([(p, "exclude", "I1", "rightly out") for p in check.sample], by=HUMAN)
    check = miss_rate(flow.store)
    assert check is not None and check.complete and check.misses == ()
    assert (check.rate, check.rate_low) == (0.0, 0.0)
    assert check.rate_high == pytest.approx(0.1135, abs=5e-4)
    assert check.recall == 1.0 and check.recall_high == 1.0
    assert check.recall_low == pytest.approx(10 / (10 + 0 * check.rate_high))  # none left: exact

    whole = _screened(tmp_path / "w", papers=14, includes=4)
    check = start_check(whole.store, HUMAN)  # all ten excludes
    rows = [(p, "exclude", "I1", "out") for p in check.sample[:9]]
    whole.decide([*rows, (check.sample[9], "include", "I1", "fits")], by=HUMAN)
    check = miss_rate(whole.store)
    assert check is not None and check.unchecked_excludes == 0
    # every exclude was checked: nothing is estimated missed, whatever the sample's rate
    assert (check.rate, check.recall, check.recall_low, check.recall_high) == (0.1, 1.0, 1.0, 1.0)


def test_refusals(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=6)
    with pytest.raises(TransitionError, match="nothing to check"):
        start_check(flow.store, HUMAN)  # the agent has not screened
    for n in range(6):
        _agent(flow, f"p-{n:02d}", "exclude")
    with pytest.raises(DecisionError, match="person"):
        start_check(flow.store, "filter-agent")
    for size in (0, 501):
        with pytest.raises(MissRateError, match="between 1 and 500"):
            start_check(flow.store, HUMAN, size=size)
    assert miss_rate(flow.store) is None  # refusals wrote nothing


@pytest.mark.blind_check
def test_hidden_verdicts_are_never_sampled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # H8-4: in a two-reviewer review every undecided paper's verdict is hidden; no check there
    from literate.core import miss_rate as module

    dual = ProjectFlow.create(tmp_path / "dual", "dual", "Dual", "systematic")
    assert dual.store.settings.reviewers == 2
    with pytest.raises(TransitionError, match="two-reviewer review has no miss-rate check"):
        start_check(dual.store, HUMAN)
    # H3-6: while a blind check is pending, its papers' verdicts are hidden and no sample is drawn
    flow = _screened(tmp_path / "single")
    agent = latest_agent_decisions(flow.store, FILTER)
    sample = calibration_sample(flow.store)
    flow.decide([(p, agent[p].decision, "I1", "as the agent") for p in sample], by=HUMAN)
    pending = pending_check(flow.store)  # the real state: labelled sample, no holdout.done yet
    held = [p for p in pending if agent[p].decision == "exclude"]
    assert held
    with pytest.raises(TransitionError, match="finish the blind check first"):
        start_check(flow.store, HUMAN)
    assert not set(pending) & set(agent_alone_excludes(flow.store))
    # and a hidden verdict is in no population or count, whatever hides it
    monkeypatch.setattr(module, "pending_check", lambda store: ())
    population = agent_alone_excludes(flow.store)
    check = start_check(flow.store, HUMAN, size=len(population))
    assert not set(pending) & set(check.sample)
    assert miss_rate(flow.store) is not None


def test_methods_where_no_check_applies(tmp_path: Path) -> None:
    # a two-reviewer review: a person screens every record blind, so no check and no false gap
    dual = project(tmp_path / "dual")
    agent_screens(dual, {p: "exclude" for p in FIXTURE})
    dual.decide([(p, "exclude", "I1", "out") for p in FIXTURE], by=HUMAN)
    text = methods(dual.store)[0]
    assert "Miss-rate check: not applicable. In a two-reviewer review" in text
    assert "is not measured" not in text
    # one reviewer who decided every agent exclude without drawing a sample
    flow = _screened(tmp_path / "single", papers=12, includes=4)
    flow.decide([(f"p-{n:02d}", "exclude", "I1", "out") for n in range(4, 12)], by=HUMAN)
    text = methods(flow.store)[0]
    assert "no sample of the current screening was needed" in text
    assert "is not measured" not in text


def test_methods_reports_the_check_or_its_absence(tmp_path: Path) -> None:
    flow = _screened(tmp_path)
    text, numbers = methods(flow.store)
    assert (
        "Miss-rate check: no sample of the records the agent excluded in the current screening "
        "was checked" in text
    )
    assert not any(key.startswith("miss_rate.") for key in numbers)
    check = start_check(flow.store, HUMAN, size=30)
    assert "A check was started but none of its sample is decided." in methods(flow.store)[0]
    rows = [(p, "exclude", "I1", "rightly out") for p in check.sample[:28]]
    flow.decide([*rows, (check.sample[28], "include", "I1", "fits")], by=HUMAN)
    text, numbers = methods(flow.store)
    assert {k: v for k, v in numbers.items() if k.startswith("miss_rate.")} == {
        "miss_rate.sample": "30",
        "miss_rate.population": "50",
        "miss_rate.checked": "29",
        "miss_rate.misses": "1",
        "miss_rate.rate": "3.4%",
        "miss_rate.rate_low": "0.6%",
        "miss_rate.rate_high": "17.2%",
        "miss_rate.included": "11",
        "miss_rate.unchecked": "21",
        "miss_rate.recall": "93.8%",
        "miss_rate.recall_low": "75.3%",
        "miss_rate.recall_high": "98.8%",
    }
    assert f"screened by {HUMAN}, who saw the agent's verdict" in text
    assert "(1 of the sample not yet checked)." in text
    assert '[93.8%](../events.jsonl "miss_rate.recall")' in text
