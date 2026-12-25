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
    load_review,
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


def _run(tmp_path: Path, folder: Path, **kw: Any) -> ReplicationResult:
    kw.setdefault("model", "fake-1")
    return run_replication(tmp_path / "projects", folder, ["Tiny_2020"], _runtime, **kw)


def test_finds_keeps_and_combined_match_a_hand_computed_case(tmp_path: Path, folder: Path) -> None:
    """Finds 3/4: the concepts match A, B and C (D says "defect" and "measures"); the six
    excluded records match too, and do not count. Keeps 3/4: A, C (unsure) and D; B is excluded.
    Combined 0.75 x 0.75; found and kept A and C, 2/4. The sample of 10 is all six excluded
    records, and WX2 of them is kept: 1/6."""
    result = _run(tmp_path, folder, sample=10)
    assert result.stopped is None and result.sample == 10
    (review,) = result.reviews
    assert (review.records, review.included, review.sampled) == (10, 4, 6)
    assert review.shares.model_dump() == {
        "finds": 0.75,
        "keeps": 0.75,
        "excluded_kept": round(1 / 6, 4),
        "combined": 0.5625,
        "found_and_kept": 0.5,
    }
    assert (review.matched, review.matched_excluded) == (0.9, 1.0)  # 9 of 10, and 6 of 6
    assert review.missed == (INCLUDED["WD"],) and review.dropped == (INCLUDED["WB"],)
    assert review.queries == ("openalex: fault AND metric",)
    assert review.concepts == ("faults: fault*", "m: metric*")
    assert [e.run for e in review.cost_estimate] == ["gather.search", "filter"]
    assert review.cost_estimate[1].items == 10
    projects = tmp_path / "projects"
    # the query agent's project has an empty library: no included study is a seed
    assert not list((projects / "eval-replication-tiny-2020-query" / "papers").glob("*"))
    assert (projects / "eval-replication-tiny-2020-screen" / "papers").is_dir()


def test_the_sample_screens_only_part_of_the_excluded_records(tmp_path: Path, folder: Path) -> None:
    result = _run(tmp_path, folder, sample=2)
    (review,) = result.reviews
    assert review.sampled == 2 and review.cost_estimate[1].items == 6
    assert review.shares.keeps == 0.75  # every included study is screened whatever the sample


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


def test_a_failed_query_agent_stops_the_run(tmp_path: Path, folder: Path) -> None:
    def down(tracker: Any) -> FakeRuntime:
        return FakeRuntime(lambda messages: FakeTurn.failure("the API is down"), tracker)

    result = run_replication(tmp_path / "p", folder, ["Tiny_2020"], down, model="fake-1")
    assert result.reviews == () and "query agent failed" in (result.stopped or "")


def _written(tmp_path: Path) -> list[str]:
    projects = tmp_path / "projects"
    return sorted(p.name for p in projects.iterdir()) if projects.exists() else []


def test_the_run_refuses_above_max_usd_and_writes_nothing(tmp_path: Path, folder: Path) -> None:
    with pytest.raises(EvalError, match="above --max-usd"):
        _run(tmp_path, folder, model="gpt-4.1-mini", max_usd=0.0001)
    assert _written(tmp_path) == []


def test_the_run_refuses_missing_records_and_existing_projects(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#675: after each refusal nothing was written to the projects folder."""
    monkeypatch.delenv("LITERATE_SEARCH")
    with pytest.raises(EvalError, match="LITERATE_SEARCH"):
        _run(tmp_path, folder)
    assert _written(tmp_path) == []
    monkeypatch.setenv("LITERATE_SEARCH", "on")
    (tmp_path / "projects" / "eval-replication-tiny-2020-screen").mkdir(parents=True)
    with pytest.raises(EvalError, match="tiny-2020-screen exists"):
        _run(tmp_path, folder)
    assert _written(tmp_path) == ["eval-replication-tiny-2020-screen"]
    (folder / "Tiny_2020.jsonl").unlink()
    with pytest.raises(EvalError, match="fetch it first"):
        _run(tmp_path, folder, slug="other")
    assert _written(tmp_path) == ["eval-replication-tiny-2020-screen"]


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
    tmp_path: Path,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.cli import main

    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: _runtime(tracker))
    out = tmp_path / "result.json"
    args = ["--reviews", "Tiny_2020", "--folder", str(folder), "--runtime", "fake"]
    args += ["--model", "fake-1", "--out", str(out)]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-replication", *args]) == 0
    result = ReplicationResult.model_validate_json(out.read_text())
    assert result.reviews[0].shares.finds == 0.75 and result.sample == 150
    assert "Tiny_2020_unjudged: 0" in capsys.readouterr().out  # the count is printed (#695)
    assert (
        main(["eval-replication", "--fetch", "--reviews", "Tiny_2020", "--folder", str(folder)])
        == 0
    )


def test_a_second_review_that_fails_keeps_the_first_and_the_command_exits_1(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#675: the run stops at the second review; the first review's result is written."""
    from literate.cli import main

    broken = {**PROTOCOL, "review_question": "How is BROKEN predicted?"}
    review = {"key": "Broken_2021", "citation": "B (2021).", "source": "a fixture"}
    (folder / "Broken_2021.yaml").write_text(yaml.safe_dump({**review, "protocol": broken}))
    (folder / "Broken_2021.jsonl").write_text((folder / "Tiny_2020.jsonl").read_text())

    def script(messages: list[Any]) -> FakeTurn:
        if any("BROKEN" in str(m.content) for m in messages):
            return FakeTurn.failure("the API is down")
        return _script(messages)

    monkeypatch.setattr(
        "literate.cli.make_runtime", lambda name, tracker, **kw: FakeRuntime(script, tracker)
    )
    out = tmp_path / "result.json"
    args = ["--reviews", "Tiny_2020,Broken_2021", "--folder", str(folder), "--runtime", "fake"]
    args += ["--model", "fake-1", "--out", str(out)]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-replication", *args]) == 1
    result = ReplicationResult.model_validate_json(out.read_text())
    assert [r.key for r in result.reviews] == ["Tiny_2020"]
    assert result.reviews[0].shares.keeps == 0.75
    assert (result.stopped or "").startswith("Broken_2021: EvalError: the query agent failed")


def _failing_on(papers: set[str] | None) -> Any:
    """A runtime whose filter agent fails on ``papers`` (``None``: on every paper)."""

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        if "Paper id: " in first:
            paper = first.split("Paper id: ", 1)[1].split("\n", 1)[0].strip()
            if papers is None or paper in papers:
                return FakeTurn.failure("the API is down")
        return _script(messages)

    return lambda tracker: FakeRuntime(script, tracker)


def test_unjudged_papers_are_recorded_and_left_out_of_the_keeps(
    tmp_path: Path, folder: Path
) -> None:
    """#688 R1-1: B (included) and WX2 (sampled) are not judged. Keeps 3/3 (A, C, D); excluded
    kept 0/5; found and kept A and C of the three judged; finds still 3/4."""
    runtime = _failing_on({"WB", "WX2"})
    result = run_replication(
        tmp_path / "p", folder, ["Tiny_2020"], runtime, model="fake-1", sample=10
    )
    assert result.stopped is None
    (review,) = result.reviews
    assert review.shares.model_dump() == {
        "finds": 0.75,
        "keeps": 1.0,
        "excluded_kept": 0.0,
        "combined": 0.75,
        "found_and_kept": round(2 / 3, 4),
    }
    assert review.unjudged == (INCLUDED["WB"], EXCLUDED["WX2"]) and review.dropped == ()


def test_a_screening_that_judges_nothing_stops_the_run(tmp_path: Path, folder: Path) -> None:
    result = run_replication(
        tmp_path / "p", folder, ["Tiny_2020"], _failing_on(None), model="fake-1", sample=10
    )
    # #695: the run stops, and the finds it paid for are kept, with the keeps unknown
    (review,) = result.reviews
    assert review.shares.finds == 0.75 and review.concepts and review.queries
    assert review.shares.keeps is None and review.shares.combined is None
    why = "EvalError: the filter agent judged none of the 10 papers"
    assert review.screening_stopped == why and result.stopped == f"Tiny_2020: {why}"
    assert review.unjudged is not None and len(review.unjudged) == 10  # every screened paper


def test_a_budget_that_runs_out_part_way_through_screening_keeps_the_finds_and_the_spend(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#695: a real budget stop, on a priced model with the fake runtime: the query agent's run
    and the first screenings are paid, then the budget refuses the next call."""
    priced = "gpt-4o-mini"

    def runtime(tracker: Any) -> FakeRuntime:
        return FakeRuntime(_script, tracker, model=priced)

    def run(name: str) -> ReplicationResult:
        return run_replication(
            tmp_path / name, folder, ["Tiny_2020"], runtime, model=priced, sample=10, max_usd=5.0
        )

    monkeypatch.setenv("LITERATE_BUDGET_USD", "5")
    whole = run("whole")  # with room for everything: what each part costs
    (full,) = whole.reviews
    query_usd, screen_usd = (e.spent_usd for e in full.cost_estimate)
    assert whole.stopped is None and query_usd > 0 and screen_usd > 0

    # The tracker refuses a call whose estimate would pass the budget, and the estimate is larger
    # than what a call then costs, so the budget that stops the screening part way is found by
    # halving: too little and the query agent cannot run, too much and everything is screened.
    low, high = 0.0, 5.0
    result = whole
    for attempt in range(40):
        budget = (low + high) / 2
        monkeypatch.setenv("LITERATE_BUDGET_USD", repr(budget))
        result = run(f"try-{attempt}")
        if not result.reviews or result.reviews[0].cost_estimate[1].spent_usd == 0:
            low = budget  # the query agent could not run, or no paper was screened: too little
        elif result.stopped is None:
            high = budget
        else:
            break
    (review,) = result.reviews
    assert review.shares.finds == 0.75 and review.concepts  # the paid finds stand
    assert review.shares.keeps is None and review.shares.combined is None
    assert review.unjudged is None  # how many were left unscreened is not known
    assert review.screening_stopped is not None and "budget" in review.screening_stopped
    assert result.stopped == f"Tiny_2020: {review.screening_stopped}"
    spent_query, spent_screen = (e.spent_usd for e in review.cost_estimate)
    assert spent_query == query_usd and 0 < spent_screen < screen_usd  # stopped part way
    assert review.cost_usd == pytest.approx(spent_query + spent_screen)
    assert result.total_cost_usd == pytest.approx(review.cost_usd)
    assert review.cost_usd <= budget  # the budget was never passed


@pytest.mark.parametrize(
    ("failing", "printed", "code"),
    [({"WB", "WX2"}, "Tiny_2020_unjudged: 2", 0), (None, "Tiny_2020_unjudged: 10", 1)],
)
def test_the_command_prints_how_many_papers_were_not_judged(
    tmp_path: Path,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failing: set[str] | None,
    printed: str,
    code: int,
) -> None:
    """#695: two papers the agent failed on; and every screened paper when it judged none."""
    from literate.cli import main

    runtime = _failing_on(failing)
    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: runtime(tracker))
    args = ["--reviews", "Tiny_2020", "--folder", str(folder), "--runtime", "fake"]
    args += ["--model", "fake-1", "--sample", "10", "--out", str(tmp_path / "result.json")]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-replication", *args]) == code
    assert printed in capsys.readouterr().out
