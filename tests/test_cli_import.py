"""``literate import``: a database export as a search record (H8-2, #382)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from literate.cli import EXIT_OK, EXIT_USER_ERROR
from literate.core.flow import ProjectFlow
from literate.core.store import ProjectStore
from tests.ingest.test_upload import _to_upload
from tests.test_cli import (  # noqa: F401  (the autouse fixture sets $USER)
    _env,
    new,
    run,
)

FIXTURES = Path(__file__).parent / "fixtures" / "exports"


def test_import(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    _to_upload(ProjectFlow(store))
    code, out, err = run(
        tmp_path,
        "--json",
        "import",
        "demo",
        str(FIXTURES / "pubmed.nbib"),
        "--source",
        "MEDLINE",
        "--platform",
        "PubMed",
        "--query",
        '"systematic review"[tiab] AND automat*[tiab]',
        "--date",
        "2026-12-01",
        "--limits",
        "2019:2023[dp]",
        "--source-type",
        "database",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    facts = json.loads(out)
    assert (facts["records_in_file"], facts["added"], facts["library_size"]) == (3, 3, 3)
    assert facts["status"] == "awaiting_review"
    run_ = ProjectStore.open(tmp_path, "demo").read_search_run(facts["run_id"])
    assert (run_.database, run_.platform, run_.limits, run_.by) == (
        "MEDLINE",
        "PubMed",
        "2019:2023[dp]",
        "dana",
    )


def test_import_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    base = ["import", "demo", str(FIXTURES / "acm.bib"), "--source", "ACM DL", "--query", "x"]
    code, _, err = run(tmp_path, *base, "--date", "2026-12-01", capsys=capsys)
    assert code == EXIT_USER_ERROR and "imported at gather.upload" in err
    _to_upload(ProjectFlow(store))
    code, _, err = run(tmp_path, *base, "--date", "1 Dec 2026", capsys=capsys)
    assert code == EXIT_USER_ERROR and "--date must be YYYY-MM-DD" in err
    with pytest.raises(SystemExit):  # argparse: the date is required
        run(tmp_path, *base, capsys=capsys)
    bad = tmp_path / "bad.ris"
    bad.write_text("TY  - JOUR\nTI  - Unclosed\n")
    code, _, err = run(
        tmp_path,
        *["import", "demo", str(bad), "--source", "Scopus", "--query", "x"],
        *["--date", "2026-12-01"],
        capsys=capsys,
    )
    assert code == EXIT_USER_ERROR and "record 1 is not closed" in err
    assert store.list_search_runs() == [] and store.list_papers() == []
