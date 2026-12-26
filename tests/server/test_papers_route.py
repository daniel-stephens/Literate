"""``GET …/papers`` reads the library in one read, however many papers it has (#548)."""

from __future__ import annotations

from typing import Any

import pytest

from literate.core.models import PaperRecord
from tests.api.backends import ApiBackend

pytestmark = pytest.mark.postgres


def test_the_paper_list_reads_the_library_once_not_paper_by_paper(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paper by paper, 30 papers took 30 reads (2,000 on a large review). The route runs on the
    server's own connection, so the reads are counted at the store; that ``read_papers`` is one
    query is tested in test_postgres_store.py."""
    from literate_server.store.postgres import PostgresStore

    flow = backend.create("lib")
    for i in range(30):
        flow.store.write_paper(PaperRecord(id=f"p{i:02d}", title=f"Paper {i}"))
    reads: list[str] = []
    one, every = PostgresStore.read_paper, PostgresStore.read_papers

    def read_paper(self: Any, paper_id: str) -> PaperRecord:
        reads.append("read_paper")
        return one(self, paper_id)

    def read_papers(self: Any) -> list[PaperRecord]:
        reads.append("read_papers")
        return every(self)

    monkeypatch.setattr(PostgresStore, "read_paper", read_paper)
    monkeypatch.setattr(PostgresStore, "read_papers", read_papers)
    listed = backend.client().get("projects/lib/papers")
    assert listed.status_code == 200
    assert [p["id"] for p in listed.json()["papers"]] == [f"p{i:02d}" for i in range(30)]
    assert reads == ["read_papers"]
