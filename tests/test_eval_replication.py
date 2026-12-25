"""The replication eval on the fake runtime and a tiny fixture review (issue H13-13d1). No
network, no LLM."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from literate.core.machine import AUTO_APPROVE_ENV
from literate.eval_replication import (
    SYNERGY_FILES,
    Record,
    ReplicationResult,
    fetch_review,
    load_review,
    parse_synergy,
    read_records,
    run_replication,
)
from literate.evaluation import EvalError
from literate.runtime.fake import FakeRuntime, FakeTurn

PROTOCOL = {
    "review_question": "How are software metrics used to predict faults?",
    "questions": [{"id": "Q1", "text": "Which metrics?", "answer_type": "text"}],
    "inclusion": [{"id": "I1", "text": "Predicts faults from metrics."}],
}
# included: A-D; the concepts (fault* AND metric*) miss D, which says "defect" and "measure"
INCLUDED = {
    "WA": "Fault prediction with code metrics",
    "WB": "Metrics that predict faults in Java",
    "WC": "Fault-proneness and process metrics",
    "WD": "Defect density and size measures",
}
EXCLUDED = {f"WX{i}": f"Fault metrics study {i}" for i in range(6)}  # matched, but not counted


@pytest.fixture(autouse=True)
def _auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "replication"
    path.mkdir()
    review = {"key": "Tiny_2020", "citation": "Tiny (2020).", "source": "a fixture"}
    (path / "Tiny_2020.yaml").write_text(yaml.safe_dump({**review, "protocol": PROTOCOL}))
    rows = [Record(id=k, title=t, abstract="", included=True) for k, t in INCLUDED.items()]
    rows += [Record(id=k, title=t, included=False) for k, t in EXCLUDED.items()]
    (path / "Tiny_2020.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in rows))
    return path


def _runtime(tracker: Any) -> FakeRuntime:
    def script(messages: list[Any]) -> FakeTurn:
        concepts = [{"name": "faults", "terms": ["fault*"]}, {"name": "m", "terms": ["metric*"]}]
        query = {"database": "openalex", "query": "fault AND metric", "rationale": "r"}
        return FakeTurn.final({"concepts": concepts, "queries": [query]})

    return FakeRuntime(script, tracker)


def _run(tmp_path: Path, folder: Path, **kw: Any) -> ReplicationResult:
    kw.setdefault("model", "fake-1")
    return run_replication(tmp_path / "projects", folder, ["Tiny_2020"], _runtime, **kw)


def test_finds_match_a_hand_computed_case(tmp_path: Path, folder: Path) -> None:
    """Of the four included studies the concepts match A, B and C (D says "defect" and
    "measures"): finds 3/4. The six excluded records match too, and do not count."""
    result = _run(tmp_path, folder)
    assert result.stopped is None
    (review,) = result.reviews
    assert (review.records, review.included, review.finds) == (10, 4, 0.75)
    assert (review.matched, review.matched_excluded) == (0.9, 1.0)  # 9 of 10, and 6 of 6
    assert review.missed == (INCLUDED["WD"],)
    assert review.queries == ("openalex: fault AND metric",)
    assert review.concepts == ("faults: fault*", "m: metric*")
    assert review.cost_estimate.run == "gather.search" and review.cost_estimate.inside
    # the query agent's project has an empty library: no included study is a seed
    assert not list((tmp_path / "projects" / "eval-replication-tiny-2020" / "papers").glob("*"))


def test_a_failed_query_agent_stops_the_run(tmp_path: Path, folder: Path) -> None:
    def down(tracker: Any) -> FakeRuntime:
        return FakeRuntime(lambda messages: FakeTurn.failure("the API is down"), tracker)

    result = run_replication(tmp_path / "p", folder, ["Tiny_2020"], down, model="fake-1")
    assert result.reviews == () and "query agent failed" in (result.stopped or "")


def test_the_run_refuses_above_max_usd_and_writes_nothing(tmp_path: Path, folder: Path) -> None:
    with pytest.raises(EvalError, match="above --max-usd"):
        _run(tmp_path, folder, model="gpt-4.1-mini", max_usd=0.0001)
    assert not (tmp_path / "projects").exists() or not any((tmp_path / "projects").iterdir())


def test_the_run_refuses_missing_records_and_existing_projects(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LITERATE_SEARCH")
    with pytest.raises(EvalError, match="LITERATE_SEARCH"):
        _run(tmp_path, folder)
    monkeypatch.setenv("LITERATE_SEARCH", "on")
    (tmp_path / "projects" / "eval-replication-tiny-2020").mkdir(parents=True)
    with pytest.raises(EvalError, match="exists"):
        _run(tmp_path, folder)
    (folder / "Tiny_2020.jsonl").unlink()
    with pytest.raises(EvalError, match="fetch it first"):
        _run(tmp_path, folder, slug="other")


def _work(wid: str, title: str | None) -> dict[str, Any]:
    abstract = {"Faults": [0], "predicted.": [2], "are": [1]}
    return {"id": f"https://openalex.org/{wid}", "doi": None, "title": title,
            "abstract_inverted_index": abstract, "publication_year": 2005}  # fmt: skip


LABELS = "openalex_id,doi,pmid,label_included\n" + "".join(
    f"https://openalex.org/{w},,,{label}\n" for w, label in (("W1", 1), ("W2", 0), ("W3", 0))
)


def test_the_synergy_parse_rebuilds_abstracts_and_drops_records_without_a_work() -> None:
    works = [_work("W1", " Fault\nprediction "), _work("W2", None)]
    (record,) = parse_synergy(LABELS, works)  # W2 has no title, W3 no work
    assert record == Record(
        id="W1",
        title="Fault prediction",
        abstract="Faults are predicted.",
        year=2005,
        included=True,
    )


def test_the_fetch_downloads_once_then_works_offline_from_the_cached_file(tmp_path: Path) -> None:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("works_0_25.json", json.dumps([_work("W1", "A"), _work("W2", "B")]))
    files = [("labels.csv", 1), ("works_1.zip", 2), ("metadata.json", 3)]
    listing = {"data": {"files": [
        {"directoryLabel": "synergy-dataset-v1.0/Tiny_2020",
         "dataFile": {"filename": name, "id": i}} for name, i in files
    ]}}  # fmt: skip
    served = {SYNERGY_FILES: json.dumps(listing).encode()}
    served |= {f"https://dataverse.nl/api/access/datafile/{i}": b"" for _, i in files}
    served["https://dataverse.nl/api/access/datafile/1"] = LABELS.encode()
    served["https://dataverse.nl/api/access/datafile/2"] = archive.getvalue()
    asked: list[str] = []

    def opener(url: str) -> bytes:
        asked.append(url)
        return served[url]

    path = fetch_review("Tiny_2020", tmp_path, opener)
    assert [r.id for r in read_records(path)] == ["W1", "W2"] and len(asked) == 3

    def offline(url: str) -> bytes:
        raise AssertionError("the cached file is read without the network")

    assert fetch_review("Tiny_2020", tmp_path, offline) == path
    with pytest.raises(EvalError, match="no dataset"):
        fetch_review("Other_2020", tmp_path, opener)


def test_a_fetch_refuses_a_dataset_with_no_included_work_and_leaves_no_file(
    tmp_path: Path,
) -> None:
    """#671 R1-1/R1-2: no partial or empty cache, and an included study is never dropped."""
    listing = {"data": {"files": [
        {"directoryLabel": "synergy-dataset-v1.0/Tiny_2020",
         "dataFile": {"filename": "labels.csv", "id": 1}}
    ]}}  # fmt: skip
    served = {SYNERGY_FILES: json.dumps(listing).encode()}
    served["https://dataverse.nl/api/access/datafile/1"] = LABELS.encode()
    with pytest.raises(EvalError, match="has no work or title"):
        fetch_review("Tiny_2020", tmp_path, served.__getitem__)
    served["https://dataverse.nl/api/access/datafile/1"] = LABELS.replace(",1\n", ",0\n").encode()
    with pytest.raises(EvalError, match="no included study"):
        fetch_review("Tiny_2020", tmp_path, served.__getitem__)
    assert not list(tmp_path.iterdir())


def test_the_run_refuses_a_repeated_review_and_a_file_naming_another(
    tmp_path: Path, folder: Path
) -> None:
    with pytest.raises(EvalError, match="named twice"):
        run_replication(tmp_path / "p", folder, ["Tiny_2020", "Tiny_2020"], _runtime)
    (folder / "Copy_2020.yaml").write_text((folder / "Tiny_2020.yaml").read_text())
    with pytest.raises(EvalError, match="not 'Copy_2020'"):
        load_review(folder, "Copy_2020")


def test_the_command_writes_the_result(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.cli import main

    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: _runtime(tracker))
    out = tmp_path / "result.json"
    args = ["--reviews", "Tiny_2020", "--folder", str(folder), "--runtime", "fake"]
    args += ["--model", "fake-1", "--out", str(out)]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-replication", *args]) == 0
    result = ReplicationResult.model_validate_json(out.read_text())
    assert result.reviews[0].finds == 0.75
    assert (
        main(["eval-replication", "--fetch", "--reviews", "Tiny_2020", "--folder", str(folder)])
        == 0
    )
