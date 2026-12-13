"""PRISMA screening and inclusion counts, the diagram and the exports (issue H4-4b)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from literate.core.decisions import FILTER_AGENT
from literate.core.flow import EXPORT_DONE, EXPORT_FAILED, ProjectFlow
from literate.core.models import Decision, PageText, PaperRecord
from literate.core.prisma import prisma, render_prisma
from literate.export.report import export_all
from tests.stages.test_filter import HUMAN, _to_filter

PAPERS = tuple(PaperRecord(id=f"p-{n}", title=f"Paper {n}", source="upload") for n in range(6))


def _agent(flow: ProjectFlow, paper: str, decision: str, criterion: str) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id=paper,
            stage="filter",
            decision=decision,  # type: ignore[arg-type]
            criterion=criterion,
            reason="agent",
            confidence=0.8,
            by=FILTER_AGENT,
            protocol_version=1,
        ),
    )


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """Six papers at filter: the agent decided p-0..p-4, people checked some, p-5 by people only."""
    flow = ProjectFlow.create(tmp_path, "prisma", "PRISMA demo", "scoping")
    _to_filter(flow, start=False, papers=PAPERS)
    _agent(flow, "p-0", "include", "I1,E1")
    _agent(flow, "p-1", "exclude", "E1")
    _agent(flow, "p-2", "exclude", "I1,E1")
    _agent(flow, "p-3", "unsure", "I1")
    _agent(flow, "p-4", "include", "I1,E1")
    flow.confirm(["p-0", "p-1"], by=HUMAN)  # confirmed
    flow.decide(
        [("p-3", "exclude", "I1", "overturned"), ("p-5", "include", "I1", "fits")], by=HUMAN
    )
    flow.store.write_pages("p-0", [PageText(page=1, text="Text of paper 0")])
    return flow


def test_screening_and_inclusion_counts(flow: ProjectFlow) -> None:
    counts = prisma(flow.store)
    screen = counts.screening
    assert screen.screened == 6 and screen.excluded == 3 and screen.unsure == 0
    assert screen.excluded_by_criterion == {"E1": 2, "I1": 2}  # p-1 E1; p-2 I1 and E1; p-3 I1
    assert screen.agent_screened_person_checked == 3  # p-0, p-1 confirmed; p-3 overturned
    assert screen.agent_screened_unchecked == 2  # p-2, p-4 stand as the agent's
    assert screen.people_only == 1  # p-5
    inc = counts.inclusion
    assert inc.included == 3  # p-0, p-4, p-5
    assert inc.not_retrieved == 2  # p-4 and p-5 have no page text
    assert inc.with_answers == 0
    assert counts.protocol_version == 1


def test_the_diagram_shows_the_counts(flow: ProjectFlow) -> None:
    counts = prisma(flow.store)
    diagram = render_prisma(counts)
    assert diagram.startswith("# PRISMA flow\n") and "```mermaid\nflowchart TD" in diagram
    assert 'scr["Records screened (n = 6)"]' in diagram
    assert 'exc["Records excluded (n = 3)<br/>E1: 2<br/>I1: 2"]' in diagram
    assert 'inc["Studies included (n = 3)<br/>with answers: 0"]' in diagram
    assert 'nr["Reports not retrieved (n = 2)"]' in diagram
    assert (
        "3 screened by the agent and checked by a person, 2 by the agent alone, 1 by people only"
        in diagram
    )
    assert render_prisma(prisma(flow.store)) == diagram  # deterministic
    numbers = [int(n) for n in re.findall(r"n = (\d+)", diagram)]
    assert len(numbers) == 9


EXPORTS = [
    "prisma.json",
    "prisma.md",
    "references.bib",
    "papers.csv",
    "screening.csv",
    "charting.csv",
    "search_strategy.md",
    "search_strategy.csv",
    "appraisal.csv",
    "fulltext_excluded.csv",
    "prisma_scr_checklist.md",
    "prisma_scr_checklist.csv",
    "methods.md",
    "availability.zip",
]


def test_export_all_writes_every_file(flow: ProjectFlow) -> None:
    from literate.core.store import REPORT_ARTIFACTS
    from literate.export.report import CHECKLIST_2020_FILES, EXPORT_FILES

    files, counts = export_all(flow.store)
    assert files == EXPORTS == list(EXPORT_FILES)  # what is written is what is listed
    assert {*EXPORT_FILES, *CHECKLIST_2020_FILES} == REPORT_ARTIFACTS  # and what the store accepts
    data = json.loads(flow.store.read_report_artifact("prisma.json"))
    assert data == counts.model_dump(mode="json")
    assert data["screening"]["screened"] == 6
    assert flow.store.read_report_artifact("prisma.md") == render_prisma(counts)
    assert flow.store.read_report_artifact("references.bib").count("@") == 6


def _to_signed_off(flow: ProjectFlow) -> None:
    machine = flow.machine
    for checkpoint in ("filter", "review", "synthesis"):
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        if checkpoint != "synthesis":
            machine.approve(checkpoint, by=HUMAN)
    from literate.core.decisions import included_papers
    from literate.export.citations import citation_keys

    store = flow.store  # a report citing the included papers, as approval needs (H8-11)
    keys = citation_keys([store.read_paper(p) for p in store.list_papers()])
    refs = "\n".join(f"- [{keys[p]}] A paper." for p in included_papers(store))
    store.write_version("report", f"# Report\n\n## References\n\n{refs}\n")


def test_signing_off_writes_the_exports(flow: ProjectFlow) -> None:
    _to_signed_off(flow)
    flow.approve("synthesis", by=HUMAN)
    assert flow.machine.is_done
    (done,) = [e for e in flow.store.read("events") if e.kind == EXPORT_DONE]
    assert done.by == HUMAN and done.stage == "synthesis"
    assert done.data["files"] == EXPORTS
    assert json.loads(flow.store.read_report_artifact("prisma.json"))["inclusion"]["included"] == 3


def test_a_failed_export_is_recorded_and_the_sign_off_stands(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    _to_signed_off(flow)

    def full_disk(*args: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "write_report_artifact", full_disk)
    flow.approve("synthesis", by=HUMAN)
    assert flow.machine.is_done
    (failed,) = [e for e in flow.store.read("events") if e.kind == EXPORT_FAILED]
    assert "no space left" in failed.data["error"]


# ---- PR #102 round 1 -----------------------------------------------------------------------------


def test_with_answers_needs_every_question(tmp_path: Path) -> None:
    from tests.stages.test_review import _to_review

    flow = ProjectFlow.create(tmp_path, "answers", "Answers", "scoping")
    _to_review(flow, start=False, blank=False)
    flow.answer(
        [(p, q, False, "", None, None) for p in ("p-long",) for q in ("Q1", "Q2", "Q3")], by=HUMAN
    )
    flow.answer([("p-two", "Q1", False, "", None, None)], by=HUMAN)  # one of three
    assert prisma(flow.store).inclusion.with_answers == 1


def test_papers_awaiting_screening_are_drawn(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    _to_filter(flow, start=False, papers=PAPERS)
    flow.decide([("p-0", "include", "I1", "fits")], by=HUMAN)
    counts = prisma(flow.store)
    assert counts.screening.awaiting == 5
    assert 'wait["Awaiting screening (n = 5)"]' in render_prisma(counts)


def test_export_reports_a_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from literate.cli import main
    from literate.core.store import ProjectStore

    flow = ProjectFlow.create(tmp_path, "full", "Full", "scoping")

    def full_disk(self: Any, name: str, content: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ProjectStore, "write_report_artifact", full_disk)
    code = main(["--projects-dir", str(tmp_path), "export", flow.store.slug])
    assert (
        code == 2 and "cannot write the reports: No space left on device" in capsys.readouterr().err
    )
