"""The replication eval on the fake runtime and a tiny fixture review (issues H13-13d1, #663, and
H13-13d2, #657). No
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
    MAX_SAMPLE,
    SYNERGY_FILES,
    Record,
    ReplicationResult,
    fetch_review,
    parse_synergy,
    read_records,
    run_replication,
    sample_excluded,
    shares,
)
from literate.evaluation import EvalError
from literate.runtime.fake import FakeRuntime, FakeTurn

PROTOCOL = {
    "review_question": "How are software metrics used to predict faults?",
    "questions": [{"id": "Q1", "text": "Which metrics?", "answer_type": "text"}],
    "inclusion": [{"id": "I1", "text": "Predicts faults from metrics."}],
    "exclusion": [{"id": "E1", "text": "Not about software."}],
}
# included: A-D; the concepts (fault* AND metric*) miss D, which says "defect" and "measure"
INCLUDED = {
    "WA": "Fault prediction with code metrics",
    "WB": "Metrics that predict faults in Java",
    "WC": "Fault-proneness and process metrics",
    "WD": "Defect density and size measures",
}
EXCLUDED = {f"WX{i}": f"Fault metrics study {i}" for i in range(6)}  # matched, but not counted
# the filter keeps A (include), C (unsure), D (include) and one excluded record, WX2
DECISIONS = {"WA": "include", "WB": "exclude", "WC": "unsure", "WD": "include", "WX2": "include"}
VERDICTS = {"include": ("met", "not_met"), "exclude": ("not_met", "not_met")}
VERDICTS["unsure"] = ("unclear", "not_met")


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


def _script(messages: list[Any]) -> FakeTurn:
    """The query agent's plan, or the filter agent's verdicts on a paper (by ``DECISIONS``)."""
    first = messages[0].content
    if "Paper id: " not in first:  # the query agent
        concepts = [{"name": "faults", "terms": ["fault*"]}, {"name": "m", "terms": ["metric*"]}]
        query = {"database": "openalex", "query": "fault AND metric", "rationale": "r"}
        return FakeTurn.final({"concepts": concepts, "queries": [query]})
    paper = first.split("Paper id: ", 1)[1].split("\n", 1)[0].strip()
    met, ex = VERDICTS[DECISIONS.get(paper, "exclude")]
    checks = [
        {"id": "I1", "verdict": met, "reason": "r"},
        {"id": "E1", "verdict": ex, "reason": "r"},
    ]
    return FakeTurn.final({"checks": checks, "reason": "r", "confidence": 0.9})


def _runtime(tracker: Any) -> FakeRuntime:
    return FakeRuntime(_script, tracker)


def test_the_run_refuses_since_the_query_agent_was_taken_out(tmp_path: Path, folder: Path) -> None:
    # #973 took the query agent out; #974 deletes this eval
    with pytest.raises(EvalError, match="the query agent was taken out"):
        _run(tmp_path, folder)
    assert _written(tmp_path) == []


def _run(tmp_path: Path, folder: Path, **kw: Any) -> ReplicationResult:
    kw.setdefault("model", "fake-1")
    return run_replication(tmp_path / "projects", folder, ["Tiny_2020"], _runtime, **kw)


def test_shares_without_studies_are_none() -> None:
    empty = shares([], [], [], {})
    assert empty.finds is None and empty.combined is None and empty.excluded_kept is None


def test_the_exclude_sample_is_seeded_and_capped() -> None:
    rows = [Record(id=f"W{i}", title="t", included=i < 2) for i in range(MAX_SAMPLE + 50)]
    first = sample_excluded(rows, 5, 0, "K")
    assert first == sample_excluded(list(reversed(rows)), 5, 0, "K")  # order does not matter
    assert first != sample_excluded(rows, 5, 1, "K") and len(first) == 5
    assert first != sample_excluded(rows, 5, 0, "L")
    assert not any(r.included for r in first)
    assert len(sample_excluded(rows, 10_000, 0, "K")) == MAX_SAMPLE
    assert sample_excluded(rows, -3, 0, "K") == []


def _written(tmp_path: Path) -> list[str]:
    projects = tmp_path / "projects"
    return sorted(p.name for p in projects.iterdir()) if projects.exists() else []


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
