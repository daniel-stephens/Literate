"""The difficult-PDF eval (H13-13c): the fixtures, the scoring and the run, without tesseract."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from literate.eval_pdfs import FIXTURES, in_order, run_pdf_eval, similarity
from literate.ingest.pdf import NoTextError, extract_pages

TRUTH = {f.name: f.truth for f in FIXTURES}


def _truth_reader(page: Any) -> str:
    """A stand-in for tesseract that reads the scan perfectly."""
    return "\n".join(TRUTH["scan.pdf"])


def test_the_fixtures_are_small_pdfs_and_only_the_scan_lacks_a_text_layer() -> None:
    assert [f.kind for f in FIXTURES] == ["scan", "two_column", "table"]
    for fixture in FIXTURES:
        data = fixture.make()
        assert data.startswith(b"%PDF-") and len(data) < 200_000
        assert data == fixture.make()  # the same bytes every time
    with pytest.raises(NoTextError):
        extract_pages(FIXTURES[0].make())
    two_column = "\n".join(p.text for p in extract_pages(FIXTURES[1].make()).pages)
    assert in_order(two_column, TRUTH["two-column.pdf"])


def test_the_scan_fixture_has_the_same_bytes_whenever_it_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #685: Pillow dates a PDF with the time of the build unless told otherwise
    import time

    from PIL import PdfImagePlugin

    real = time.gmtime
    scan = FIXTURES[0]
    built = []
    for now in (1_800_000_000, 1_900_000_000):  # 2027 and 2030

        def gmtime(seconds: float | None = None, now: int = now) -> time.struct_time:
            return real(now if seconds is None else seconds)

        monkeypatch.setattr(PdfImagePlugin.time, "gmtime", gmtime)
        built.append(scan.make())
    assert built[0] == built[1]
    assert b"D:19700101000000Z" in built[0]


def test_similarity_is_one_for_the_same_text_and_less_for_scrambled_order() -> None:
    truth = "\n".join(TRUTH["two-column.pdf"])
    assert similarity(truth, truth) == 1.0
    assert similarity("  " + truth.upper().replace("\n", "   "), truth) == 1.0
    scrambled = "\n".join(reversed(TRUTH["two-column.pdf"]))
    assert similarity(scrambled, truth) < 0.9
    assert similarity("", truth) == 0.0 and similarity("", "") == 1.0


def test_in_order_needs_every_part_after_the_one_before() -> None:
    assert in_order("Model Accuracy Alpha 0.71", ["Model", "Accuracy", "Alpha", "0.71"])
    assert not in_order("Model Alpha Accuracy 0.71", ["Model", "Accuracy", "Alpha", "0.71"])
    assert not in_order("Model Accuracy", ["Model", "Accuracy", "Cost"])
    assert not in_order("0.711", ["0.71"])  # whole cells, not part of another


def test_with_ocr_every_fixture_is_read_and_passes() -> None:
    result = run_pdf_eval(_truth_reader)
    assert result.passed and result.total_cost_usd == 0.0
    scan, two_column, table = result.files
    assert scan.ocr_pages == [1] and scan.similarity == 1.0 and scan.passed
    assert two_column.order_kept and table.order_kept and two_column.ocr_pages == []
    assert all(f.skipped is None and f.error is None for f in result.files)


def test_without_tesseract_the_scan_is_skipped_and_the_rest_scored() -> None:
    result = run_pdf_eval(None)
    scan, *rest = result.files
    assert scan.skipped == "tesseract is not installed, so a scan cannot be read"
    assert scan.similarity is None and scan.passed is None
    assert all(f.passed for f in rest) and result.passed


def test_a_bad_reading_fails_and_an_unreadable_scan_scores_zero() -> None:
    def scrambled(page: Any) -> str:
        return "\n".join(reversed(TRUTH["scan.pdf"]))

    def broken(page: Any) -> str:
        raise RuntimeError("no")

    bad = run_pdf_eval(scrambled)
    assert not bad.passed and bad.files[0].order_kept is False
    none = run_pdf_eval(broken)
    assert none.files[0].similarity == 0.0 and none.files[0].passed is False
    assert none.files[0].error is not None and "NoTextError" in none.files[0].error


def _wrong_reader(image: Any) -> str:
    return "nothing like the page"


@pytest.mark.parametrize(("reader", "code"), [(_truth_reader, 0), (None, 0), (_wrong_reader, 1)])
def test_literate_eval_pdfs_writes_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: Any, code: int
) -> None:
    from literate.cli import main

    monkeypatch.setattr("literate.cli.ocr.reader", lambda: reader)
    out = tmp_path / "pdfs.json"
    assert main(["eval-pdfs", "--out", str(out)]) == code
    data = json.loads(out.read_text())
    assert [f["name"] for f in data["files"]] == ["scan.pdf", "two-column.pdf", "table.pdf"]
    assert (data["files"][0]["skipped"] is not None) == (reader is None)


def test_the_script_writes_the_fixtures_and_their_truth(tmp_path: Path) -> None:
    script = Path(__file__).parents[1] / "scripts" / "make_eval_pdfs.py"
    spec = importlib.util.spec_from_file_location("make_eval_pdfs", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main([str(tmp_path)]) == 0
    assert (tmp_path / "table.pdf").read_bytes() == FIXTURES[2].make()
    assert (tmp_path / "scan.txt").read_text().splitlines() == TRUTH["scan.pdf"]
