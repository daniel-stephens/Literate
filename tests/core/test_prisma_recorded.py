"""The flow diagram with searches run on the databases' own sites (#1056, the owner's rule of
2027-01-01): their recorded counts are the records identified, the uploads are the papers they
found, and the records not uploaded are excluded before upload."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.models import Event, PaperRecord
from literate.core.prisma import prisma, prisma_2020, render_prisma
from literate.core.queryplan import QUERY_HELP_KIND, Concept, PlannedQuery, QueryPlan, plan_to_yaml
from tests.core.test_prisma_2020 import PROTOCOL
from tests.stages.test_filter import _to_filter

PAPERS = (
    *(PaperRecord(id=f"u-{n}", title=f"Uploaded {n}", found_via="upload") for n in range(3)),
    PaperRecord(id="s-0", title="From references", found_via="snowball"),
)


def _review(tmp_path: Path, review_type: str, recorded: tuple[int, ...] = (340, 60)) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path / review_type, "rec", "Recorded", review_type)
    _to_filter(flow, PROTOCOL, start=False, papers=PAPERS)
    for n in range(3):
        flow.store.append("events", Event(kind="ingest.done", data={"paper_id": f"u-{n}"}))
    databases = ("scopus", "web_of_science")
    queries = tuple(
        PlannedQuery(database=db, query=f"Q{i}", retrieved=n, searched_on=date(2027, 1, 1))
        for i, (db, n) in enumerate(zip(databases, recorded, strict=False))
    )
    if queries:
        plan = QueryPlan(
            protocol_version=1, concepts=(Concept(name="x", terms=("x",)),), queries=queries
        )
        flow.store.write_version(QUERY_HELP_KIND, plan_to_yaml(plan))
    return flow


def test_prisma_2020_counts_recorded_searches_and_the_records_not_uploaded(
    tmp_path: Path,
) -> None:
    counts = prisma_2020(_review(tmp_path, "systematic").store)
    assert counts.records_from_recorded_searches == 400
    assert counts.excluded_before_upload == 397  # 400 retrieved, 3 uploaded
    assert counts.uploads_from_recorded_searches
    # the uploads are the searches' papers: the databases column; citation searching stays other
    assert counts.databases_and_registers.records_identified == 3
    assert counts.other_methods.records_identified == 1
    text = render_prisma(counts)
    assert "Databases (n = 400)" in text
    assert "Scopus: 340" in text and "Web of Science: 60" in text
    assert "Excluded before upload (screened on the database site) (n = 397)" in text
    assert "Uploads (n = 0)" in text
    assert "screened on the database site: they are the records excluded before upload" in text


def test_the_one_phase_flow_shows_the_recorded_searches_and_the_gap(tmp_path: Path) -> None:
    counts = prisma(_review(tmp_path, "scoping").store)
    assert counts.identification.excluded_before_upload == 397
    assert [r.records for r in counts.identification.recorded] == [340, 60]
    text = render_prisma(counts)
    assert "Records identified on the databases' own sites (n = 400)" in text
    assert "Excluded before upload, screened on the database site (n = 397)" in text
    assert "rec --> up" in text


def test_without_recorded_searches_the_flows_are_unchanged(tmp_path: Path) -> None:
    for review_type in ("systematic", "scoping"):
        store = _review(tmp_path, review_type, recorded=()).store
        text = render_prisma(prisma_2020(store) if review_type == "systematic" else prisma(store))
        assert "Excluded before upload" not in text and "own sites" not in text
    counts = prisma_2020(_review(tmp_path / "again", "systematic", recorded=()).store)
    assert counts.other_methods.records_identified == 4  # uploads stay under other methods
    assert counts.excluded_before_upload == 0


def test_more_uploads_than_records_recorded_is_never_a_negative_gap(tmp_path: Path) -> None:
    counts = prisma_2020(_review(tmp_path, "systematic", recorded=(1, 1)).store)
    assert counts.excluded_before_upload == 0
