"""The search-strategy appendix lists each imported export (H8-2, #382; PRISMA-S)."""

from __future__ import annotations

import csv
from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.export.strategy import (
    STRATEGY_COLUMNS,
    search_strategy,
    search_strategy_csv,
    search_strategy_md,
)
from literate.ingest.imports import import_export
from tests.ingest.test_imports import FIXTURES, SCOPUS, WOS
from tests.ingest.test_upload import HUMAN, _to_upload


def _imported(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_upload(flow)
    for name, details in (("scopus.ris", SCOPUS), ("wos.ris", WOS)):
        import_export(flow, name, (FIXTURES / name).read_bytes(), details, by=HUMAN)
    return flow


def test_markdown_lists_every_field_of_each_import(tmp_path: Path) -> None:
    strategy = search_strategy(_imported(tmp_path).store)
    assert [i.source for i in strategy.imports] == ["Scopus", "Web of Science Core Collection"]
    md = search_strategy_md(strategy)
    assert "## Imported database exports" in md
    for text in (
        "### Scopus (import `import-",
        "| Source type | database |",
        "| Platform | none recorded |",
        "| Platform | Clarivate |",
        "| Date of search | 2026-12-01 |",
        "| Limits | 2019-2023; English |",
        "| Filters | Document type: Article, Conference Paper |",
        "| File | scopus.ris |",
        f"by {HUMAN}",
        "4 records in the file; duplicates removed: 3 (1 within the file); added: 1.",
        SCOPUS.query,
        "| Retrieved from databases | 8 |",
        "| Duplicates removed | 3 |",
    ):
        assert text in md, text


def test_csv_has_a_row_per_import(tmp_path: Path) -> None:
    flow = _imported(tmp_path)
    rows = list(csv.DictReader(search_strategy_csv(search_strategy(flow.store)).splitlines()))
    assert all(tuple(r) == STRATEGY_COLUMNS for r in rows)
    imports = [r for r in rows if r["source"] == "import"]
    assert [(r["database"], r["searched_at"], r["records"]) for r in imports] == [
        ("Scopus", "2026-12-01", "4"),
        ("Web of Science Core Collection", "2026-12-02", "4"),
    ]
    first = imports[0]
    assert first["query"] == SCOPUS.query and first["limits"] == SCOPUS.limits
    assert (first["filters"], first["source_type"], first["file"]) == (
        SCOPUS.filters,
        "database",
        "scopus.ris",
    )
    assert len(first["file_sha256"]) == 64 and first["approved_by"] == HUMAN
    assert imports[1]["platform"] == "Clarivate"
    upload = [r for r in rows if r["source"] == "upload"]
    assert upload[0]["platform"] == ""  # older rows are padded to the new columns

