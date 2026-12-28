"""The review and appraisal gates read their lists from one function each (#966), so the
progress route (#965) can show the same lists the gates refuse on."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.answers import review_open
from literate.core.appraisal import appraisal_gate, appraisal_open
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeTurn
from tests.stages import test_appraisal, test_review
from tests.stages.test_filter import HUMAN


def test_the_review_gate_refuses_on_review_open(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow, blank=False)  # p-long and p-two included
    store = flow.store
    assert review_open(store).unanswered == ("p-long", "p-two")
    tracker = CostTracker(store, budget_usd=5.0)
    for paper in ("p-long", "p-two"):
        outcome, _ = test_review._answer(
            flow, tracker, FakeTurn.final(test_review._output()), paper=paper
        )
        assert outcome.ok
    blocked = review_open(store)
    assert blocked.unanswered == () and blocked.calibration == ("p-long", "p-two")
    assert blocked.papers_to_check() == ["p-long", "p-two"]
    flow.machine.submit("review", by="review-agent")
    with pytest.raises(TransitionError, match=r"calibration is incomplete \(p-long, p-two"):
        flow.approve("review", by=HUMAN)


def test_the_appraisal_gate_refuses_on_appraisal_open(tmp_path: Path) -> None:
    flow = test_appraisal.at_appraisal(tmp_path)  # s1 (reports a and b) and c
    store = flow.store
    blocked = appraisal_open(store)
    assert len(blocked.included) == 2 and blocked.appraised == ()
    assert set(blocked.textless + blocked.waiting) == set(blocked.included)
    assert blocked.studies_to_confirm() == []
    assert appraisal_gate(store, HUMAN) == "2 included studies are not appraised (s1, c)"
    outcome, _ = test_appraisal._run(flow)
    assert outcome.ok
    blocked = appraisal_open(store)
    assert blocked.appraised == blocked.included
    assert blocked.studies_to_confirm() == ["s1", "c"]  # the agent's judgements wait
    refusal = appraisal_gate(store, HUMAN)
    first = ", ".join(f"{study} {item}" for study, item in blocked.open_items[:5])
    assert refusal == (
        f"{len(blocked.open_items)} judgements are not confirmed or overridden by a person "
        f"({first}, …)"
    )
