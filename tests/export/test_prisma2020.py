"""The PRISMA 2020 checklist of a systematic review (issue H8-7b, #387).

Built on the fixture store of ``tests/core/test_prisma_2020.py``, which writes the record shapes of
the contract (#381) directly.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.models import Appraisal, Decision, Registration
from literate.export.prisma2020 import (
    CHECKLIST_2020_CSV,
    CHECKLIST_2020_MD,
    ITEMS_2020,
    checklist_2020_csv,
    checklist_2020_md,
    prisma_2020_checklist,
)
from literate.export.report import CHECKLIST_2020_FILES, EXPORT_FILES, export_all, export_files
from tests.api.backends import ApiBackend
from tests.core.test_prisma_2020 import HUMAN, PAPERS, PROTOCOL
from tests.core.test_prisma_2020 import flow as two_phase  # noqa: F401  (a fixture)
from tests.export.test_methods import _bundle
from tests.stages.test_filter import _to_filter

EXPECTED = [
    "1", "2", "3", "4", "5", "6", "7", "8", "9", "10a", "10b", "11", "12", "13a", "13b",
    "13c", "13d", "13e", "13f", "14", "15", "16a", "16b", "17", "18", "19", "20a", "20b",
    "20c", "20d", "21", "22", "23a", "23b", "23c", "23d", "24a", "24b", "24c", "25", "26", "27",
]  # fmt: skip
"""Every PRISMA 2020 item and sub-item in order (Page et al., BMJ 2021;372:n71, table 1)."""


def _by_item(flow: ProjectFlow) -> dict[str, tuple[str, str, tuple[str, ...]]]:
    return {
        i.item: (i.status, i.recorded, i.where) for i in prisma_2020_checklist(flow.store).items
    }


def test_every_item_and_sub_item_in_order(two_phase: ProjectFlow) -> None:  # noqa: F811
    checklist = prisma_2020_checklist(two_phase.store)
    assert [i.item for i in checklist.items] == EXPECTED == [n for n, _, _ in ITEMS_2020]
    assert {i.section for i in checklist.items} == {
        "Title", "Abstract", "Introduction", "Methods", "Results", "Discussion",
        "Other information",
    }  # fmt: skip
    assert all(i.status in ("reported", "partly", "not reported") for i in checklist.items)
    assert all(i.recorded for i in checklist.items)
    assert checklist.name == "PRISMA 2020" and checklist.review_type == "systematic"


def test_items_are_computed_from_the_store(two_phase: ProjectFlow) -> None:  # noqa: F811
    items = _by_item(two_phase)
    assert items["2"][0] == "not reported" and "PRISMA 2020 for Abstracts" in items["2"][1]
    assert items["5"][0] == "reported" and "E2: No data" in items["5"][1]
    assert items["6"][0] == "partly"  # the imports carry no search date
    assert "Scopus (database" in items["6"][1] and "CT.gov (register" in items["6"][1]
    assert items["7"][0] == "partly" and "0 with query and date" in items["7"][1]
    assert "Full text: 0 decisions by the agent, 6 by people (0 made blind" in items["8"][1]
    assert "2 records with a final 'unsure' on title and abstract went on" in items["8"][1]
    assert items["10a"][0] == "not reported"  # the protocol names no outcomes
    assert items["10b"][0] == "reported" and "Q1: Which benchmark?" in items["10b"][1]
    assert items["11"][0] == "partly"  # a tool is set; nothing appraised yet
    assert items["13d"][0] == "not reported" and items["15"][0] == "not reported"
    assert items["14"][0] == "not reported" and "no synthesis plan is recorded" in items["14"][1]
    assert items["21"] == (
        "not reported",
        "Not recorded by the project: no assessment of reporting bias is recorded.",
        (),
    )
    assert items["16a"][0] == "partly" and "studies included: 2 in 3 reports" in items["16a"][1]
    assert items["16a"][2] == ("prisma.json", "prisma.md")
    assert "E1 1, other 1" in items["16b"][1]
    assert items["18"][0] == "not reported"
    assert items["24a"][0] == "not reported" and items["25"][0] == "not reported"
    assert items["24c"] == ("reported", "The protocol was not amended.", items["24c"][2])
    assert "2 reports could not be retrieved" not in items["23c"][1]
    assert "1 reports could not be retrieved" in items["23c"][1]


def test_registration_support_appraisal_and_blind_screening(two_phase: ProjectFlow) -> None:  # noqa: F811
    store = two_phase.store
    store.update_meta(
        registration=Registration(
            registry="OSF Registries", id="abc12", registered_on=date(2026, 3, 1)
        ),
        funding="None.",
        competing_interests="None declared.",
    )
    store.append(
        "appraisals",
        Appraisal(id="a1", study_id="S1", paper_id="d-0", tool="se-checklist", tool_version="1",
                  item_id="Q1", judgement="yes", reason="stated", by=HUMAN),
    )  # fmt: skip
    store.append(
        "decisions",
        Decision(paper_id="u-2", stage="filter.fulltext", decision="exclude", criterion="E2",
                 reason="blind", confidence=1.0, by=HUMAN, protocol_version=1, blind=True),
    )  # fmt: skip
    items = _by_item(two_phase)
    assert items["24a"] == ("reported", "OSF Registries, abc12, 2026-03-01.", ("project.yaml",))
    assert items["25"][:2] == ("reported", "None.")
    assert items["26"][:2] == ("reported", "None declared.")
    assert items["11"][0] == "reported" and "se-checklist 1" in items["11"][1]
    assert items["18"][:2] == ("partly", "1 of 2 included studies appraised.")
    assert "7 by people (1 made blind" in items["8"][1]


def test_export_writes_the_2020_checklist_for_a_systematic_review(two_phase: ProjectFlow) -> None:  # noqa: F811
    store = two_phase.store
    files, _ = export_all(store)
    swap = dict(
        zip(
            ("prisma_scr_checklist.md", "prisma_scr_checklist.csv"),
            CHECKLIST_2020_FILES,
            strict=True,
        )
    )
    expected = [swap.get(f, f) for f in EXPORT_FILES]  # in place: the methods bundle stays last
    assert files == list(export_files(store)) == expected
    checklist = prisma_2020_checklist(store)
    md = store.read_report_artifact(CHECKLIST_2020_MD)
    assert md == checklist_2020_md(checklist) and md.count("\n| ") == len(EXPECTED) + 1
    rows = list(csv.reader(io.StringIO(store.read_report_artifact(CHECKLIST_2020_CSV))))
    assert rows[0] == ["item", "section", "topic", "status", "recorded", "where"]
    assert [r[0] for r in rows[1:]] == EXPECTED
    assert store.read_report_artifact(CHECKLIST_2020_CSV) == checklist_2020_csv(checklist)
    assert store.report_artifact_path("prisma_scr_checklist.md") is None
    # the availability bundle holds the 2020 checklist it was exported with (#417)
    _, names, manifest = _bundle(store)
    for name in CHECKLIST_2020_FILES:
        assert f"reports/{name}" in names
    assert {f"reports/{name}" for name in CHECKLIST_2020_FILES} <= {
        entry["path"] for entry in manifest["files"]
    }
    assert not {f"reports/{name}" for name in swap} & names  # neither PRISMA-ScR file


def test_a_scoping_review_keeps_prisma_scr(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "sc", "Scoping", "scoping")
    _to_filter(flow, PROTOCOL, start=False, papers=PAPERS)
    files, _ = export_all(flow.store)
    assert files == list(EXPORT_FILES) == list(export_files(flow.store))
    assert flow.store.report_artifact_path(CHECKLIST_2020_MD) is None


def test_the_reports_api_lists_and_serves_the_2020_checklist(
    backend: ApiBackend,
    two_phase: ProjectFlow,  # noqa: F811  (after backend: on Django it is built in Postgres)
) -> None:
    client = backend.client(raise_server_exceptions=False)
    assert client.post("/projects/sr/export").status_code == 200
    names = [f["name"] for f in client.get("/projects/sr/reports").json()["files"]]
    assert CHECKLIST_2020_MD in names and CHECKLIST_2020_CSV in names
    assert not any(n.startswith("prisma_scr_checklist") for n in names)
    got = client.get(f"/projects/sr/reports/{CHECKLIST_2020_MD}")
    assert got.status_code == 200 and got.text.startswith("# PRISMA 2020 checklist")


TWO_PEOPLE = re.compile(r"\b(2|two) (human )?reviewers?\b|reviewer\(s\)", re.IGNORECASE)
"""What no export may say: one person screened, blind against the agent (#430)."""


def test_reporting_bias_items_point_at_the_plan_and_the_certainty(
    two_phase: ProjectFlow,  # noqa: F811
) -> None:
    """#444: items 14 and 21 said nothing was recorded while the plan and the certainty
    assessment both hold a reporting-bias entry."""
    store = two_phase.store
    store.write_version("synthesis_plan", "plan: a plan\n")
    assert _by_item(two_phase)["14"] == (
        "partly",
        "The synthesis plan v1 holds how reporting bias is considered.",
        ("synthesis-plan.v001.yaml",),
    )
    assert _by_item(two_phase)["21"][0] == "not reported"  # planned, not yet assessed
    store.write_version("certainty", "rows: some rows\n")
    assert _by_item(two_phase)["21"] == (
        "partly",
        "Certainty assessment v1 rates reporting bias for each outcome.",
        ("certainty.v001.yaml",),
    )


def test_item_8_says_the_agent_learned_only_once_a_guide_was_adopted(
    two_phase: ProjectFlow,  # noqa: F811
) -> None:
    from literate.core.guide import GUIDE_ADOPTED
    from literate.core.models import Event

    event = Event(kind=GUIDE_ADOPTED, stage="filter", by=HUMAN, data={"version": 1})
    two_phase.store.append("events", event)
    recorded = _by_item(two_phase)["8"][1]
    assert (
        "This is not two independent people: the agent's screening guide learns from the same "
        "person's labels. The counts say what was done." in recorded
    )
    assert "no screening guide" not in recorded


def test_item_8_says_who_screened(two_phase: ProjectFlow) -> None:  # noqa: F811
    recorded = _by_item(two_phase)["8"][1]
    assert recorded.startswith(
        "Screeners (the review type's method): one person screens each record blind to the "
        "agent's verdict, the agent screens it independently, and a person adjudicates each "
        "disagreement. This is not two independent people"
    )
    assert "The counts say what was done. Title and abstract:" in recorded
    # no guide was adopted in this review, so nothing says the agent learned from one (#444)
    assert "no screening guide written from the person's labels was adopted" in recorded
    assert "learns from" not in recorded
    assert not TWO_PEOPLE.search(recorded)
    files, _ = export_all(two_phase.store)
    for name in files:
        if name.endswith((".md", ".csv", ".json")):
            text = two_phase.store.read_report_artifact(name)
            assert not TWO_PEOPLE.search(text), name
