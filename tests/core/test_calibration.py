"""Calibration: the sample, agreement and Cohen's kappa against hand-computed values (H3-2b)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.calibration import (
    agreement,
    calibration_report,
    calibration_sample,
    cohen_kappa,
)
from literate.core.decisions import FILTER_AGENT
from literate.core.flow import ProjectFlow
from literate.core.models import Decision, PaperRecord
from tests.stages.test_filter import HUMAN, _to_filter


@pytest.mark.parametrize(
    ("pairs", "share", "kappa"),
    [
        ([("include", "include"), ("exclude", "exclude")], 1.0, 1.0),  # pe 0.5
        (  # chance level: po 0.5, pe 0.5
            [
                ("include", "include"),
                ("include", "exclude"),
                ("exclude", "include"),
                ("exclude", "exclude"),
            ],
            0.5,
            0.0,
        ),
        (  # po 0.8, pe 0.5, kappa 0.6
            list(zip("iiiiieeeee", "iiiieeeeei", strict=True)),
            0.8,
            0.6,
        ),
        (  # three values: po 0.5, pe 6/16, kappa 0.2
            [
                ("include", "include"),
                ("exclude", "exclude"),
                ("unsure", "include"),
                ("include", "unsure"),
            ],
            0.5,
            0.2,
        ),
        ([("include", "exclude"), ("exclude", "include")], 0.0, -1.0),  # always opposite
        ([("include", "include"), ("include", "include")], 1.0, None),  # one value: undefined
        ([], None, None),
    ],
)
def test_agreement_and_kappa(
    pairs: list[tuple[str, str]], share: float | None, kappa: float | None
) -> None:
    assert agreement(pairs) == (None if share is None else pytest.approx(share))
    assert cohen_kappa(pairs) == (None if kappa is None else pytest.approx(kappa))


def _flow(tmp_path: Path, slug: str = "demo", papers: int = 30) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, slug, "Demo", "scoping")
    records = tuple(PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}") for n in range(papers))
    _to_filter(flow, start=False, papers=records)
    return flow


def test_the_sample_is_seeded_and_sized(tmp_path: Path) -> None:
    flow = _flow(tmp_path / "a")
    sample = calibration_sample(flow.store)
    assert len(sample) == 20 == flow.store.settings.calibration_size
    assert len(set(sample)) == 20 and sample != sorted(sample)  # shuffled
    assert calibration_sample(_flow(tmp_path / "b").store) == sample  # same slug and version
    assert calibration_sample(_flow(tmp_path / "c", slug="other").store) != sample
    flow.store.update_meta(protocol_version=2)  # a new protocol draws a new sample
    assert calibration_sample(flow.store) != sample


def test_a_small_library_is_sampled_whole(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=5)
    assert sorted(calibration_sample(flow.store)) == [f"p-{n:02d}" for n in range(5)]


def _agent(flow: ProjectFlow, paper: str, decision: str) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id=paper,
            stage="filter",
            decision=decision,  # type: ignore[arg-type]
            criterion="I1",
            reason="agent",
            confidence=0.8,
            by=FILTER_AGENT,
            protocol_version=1,
        ),
    )


def test_the_report_pairs_agent_and_person_on_the_sample(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=4)
    sample = calibration_sample(flow.store)
    a, b, c, _ = sample
    for paper, decision in ((a, "include"), (b, "exclude"), (c, "include")):
        _agent(flow, paper, decision)
    flow.decide([(a, "include", "I1", "fits"), (b, "include", "manual", "close enough")], by=HUMAN)
    report = calibration_report(flow.store)
    assert report.sample == tuple(sample) and not report.complete
    assert report.labelled == (a, b) and report.screened == (a, b, c)
    assert report.n == 2 and report.agreement == 0.5
    assert report.kappa == pytest.approx(0.0)  # agent i/e, person i/i: pe 0.5, po 0.5
    assert [(d.paper_id, d.agent, d.human) for d in report.disagreements] == [
        (b, "exclude", "include")
    ]
    flow.decide([(b, "exclude", "E1", "on second look")], by="lee")  # the newest person's wins
    assert calibration_report(flow.store).agreement == 1.0


def test_a_send_back_voids_the_agent_side_only(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=2)
    a, b = calibration_sample(flow.store)
    _agent(flow, a, "include")
    _agent(flow, b, "include")
    flow.decide([(a, "include", "I1", "y"), (b, "exclude", "E1", "n")], by=HUMAN)
    flow.start_drafting("filter", by=FILTER_AGENT)
    flow.submit("filter", by=FILTER_AGENT)
    flow.send_back("filter", "look again", by=HUMAN)
    report = calibration_report(flow.store)
    assert report.labelled == (a, b) and report.screened == () and report.n == 0
    assert report.agreement is None and report.kappa is None


def test_adding_a_paper_moves_at_most_one_place(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=30)
    before = calibration_sample(flow.store)
    flow.store.write_paper(PaperRecord(id="p-new", title="A late arrival"))
    after = calibration_sample(flow.store)
    assert len(set(before) - set(after)) <= 1
    assert [p for p in after if p != "p-new"] == [p for p in before if p in after]
