"""Tests of running the head-to-head judge (#927). The judge is never called: a fake stands in,
or the CLI is absent."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from literate.core.machine import AUTO_APPROVE_ENV
from literate.eval_headtohead import run_screen
from literate.eval_headtohead_extract import ExtractResult, run_extract
from literate.eval_judge import JudgeError
from literate.eval_judge_run import (
    NO_CLI,
    adjudication_sample,
    claude_judge,
    judge_extract,
    judge_screen,
)
from tests.test_eval_headtohead import KEY, _runtime, papers  # noqa: F401  (the PDFs fixture)
from tests.test_eval_headtohead_extract import _extract_runtime, _key

NUGGETS = {"nuggets": [
    {"id": "N1", "text": "Sleep loss impairs recall.", "importance": "vital"},
    {"id": "N2", "text": "Most studies are small.", "importance": "okay"},
]}  # fmt: skip


@pytest.fixture(autouse=True)
def _auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")


def _extracted(tmp_path: Path, papers: Path, findings: bool = True) -> tuple[Path, ExtractResult]:  # noqa: F811
    folder, _ = _key(tmp_path, papers)
    if findings:
        (folder / "nuggets.yaml").write_text(yaml.safe_dump(NUGGETS))
        (folder / "findings.md").write_text("The review finds sleep loss impairs recall.")
    result = run_extract(
        tmp_path / "projects", folder, papers, _extract_runtime, slug="ex", model="fake-1"
    )
    assert result.stopped is None
    return folder, result


class FakeJudge:
    """Answers each rubric by its prompt: every extraction item correct, N1 supported, and
    always "A" in a comparison (a judge with a position bias)."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, system: str, prompt: str) -> str:
        self.prompts.append(prompt)
        if "REFERENCE answer" in prompt:
            ids = re.findall(r'"id": "([^"]+)"', prompt)
            return json.dumps(
                {"ratings": [{"id": i, "rating": "correct", "why": "w"} for i in ids]}
            )
        if "FINDINGS:" in prompt:
            return json.dumps({"ratings": [{"id": "N1", "rating": "supported", "evidence": "e"}]})
        if "SYNTHESIS A" in prompt:
            dims = ("coverage", "specificity", "groundedness", "balance", "organisation", "overall")
            return json.dumps({d: {"winner": "A", "why": "w"} for d in dims})
        if "=== PAPER" in prompt:
            n = len(re.findall(r"=== PAPER (\d+)", prompt))
            first = int(re.search(r"=== PAPER (\d+)", prompt).group(1))  # type: ignore[union-attr]
            one = {"decision": "exclude", "criterion": "E1", "certainty": "clear", "why": "w"}
            return json.dumps({"decisions": [{"paper": first + i, **one} for i in range(n)]})
        raise AssertionError("an unexpected prompt")


def test_without_the_cli_every_measure_says_not_measured(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#927: the judge's CLI absent, nothing is guessed: each measure says why it is missing."""
    monkeypatch.setattr("literate.eval_judge_run.shutil.which", lambda name: None)
    assert claude_judge() is None
    folder, result = _extracted(tmp_path, papers)
    measures = judge_extract(result, folder, None)
    assert set(measures) == {"extraction", "coverage", "pairwise"}
    assert all(m.value is None and m.not_measured == NO_CLI for m in measures.values())


def test_a_key_without_findings_says_which_file_it_lacks(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    folder, result = _extracted(tmp_path, papers, findings=False)
    measures = judge_extract(result, folder, FakeJudge())
    assert measures["extraction"].value == {"correct": 1, "partly": 0, "wrong": 0, "unrated": 0}
    assert measures["coverage"].not_measured == "not measured: the key has no nuggets.yaml"
    assert measures["pairwise"].not_measured == "not measured: the key has no findings.md"


def test_the_judge_rates_extraction_coverage_and_both_orders(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    """One free-text answer rated correct; coverage N1 supported (1 of 2, vital 1 of 1); the
    pair asked twice, and a judge that always says A splits between the two sides."""
    folder, result = _extracted(tmp_path, papers)
    judge = FakeJudge()
    m = judge_extract(result, folder, judge)
    assert m["extraction"].value["correct"] == 1
    assert m["coverage"].value == {
        "coverage_all": 0.5,
        "coverage_vital": 1.0,
        "contradicted": 0,
        "unrated": 1,
    }
    orders = m["pairwise"].value
    assert [o["order"] for o in orders] == ["app_first", "published_first"]
    assert [o["overall"] for o in orders] == ["app", "published"]
    assert sum("SYNTHESIS A" in p for p in judge.prompts) == 2


def test_an_unreadable_answer_is_not_measured_with_the_reason(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    folder, result = _extracted(tmp_path, papers)
    m = judge_extract(result, folder, lambda system, prompt: "I would rather not.")
    assert all(
        (x.not_measured or "").startswith("not measured: the judge answered no JSON")
        for x in m.values()
    )

    def broken(system: str, prompt: str) -> str:
        raise JudgeError("the judge exited 1: boom")

    assert (
        judge_extract(result, folder, broken)["extraction"].not_measured
        == "not measured: the judge exited 1: boom"
    )


def test_a_screen_result_is_adjudicated_blind(tmp_path: Path, papers: Path) -> None:  # noqa: F811
    """The fixture run's full text: alpha include (tp), beta exclude (fn), gamma exclude (tn),
    delta include (fp); all four are sampled. A judge that excludes everything sides with the
    review on delta and with the app on beta, and agrees with the review on gamma only."""
    root = tmp_path / "projects"
    result = run_screen(root, KEY, papers, _runtime, slug="scr", model="fake-1")
    assert {r.key for r in adjudication_sample(result.full_text)} == {
        "alpha",
        "beta",
        "gamma",
        "delta",
    }
    judge = FakeJudge()
    m = judge_screen(result, KEY, papers, root, judge)["adjudication"].value
    assert (m["sampled"], m["undecided"], m["disagreements"]) == (4, 0, 2)
    assert (m["judge_sides_with_review"], m["judge_sides_with_app"]) == (1, 1)
    assert (m["controls"], m["judge_agrees_on_controls"]) == (2, 1)
    assert all("Study text of" in p for p in judge.prompts)  # the papers' own text
    assert not any(re.search(r"\b(include|exclude)d? by\b", p) for p in judge.prompts)


def test_the_sample_is_seeded() -> None:
    from literate.eval_headtohead import Judged

    rows = [
        Judged(key=f"k{i}", gold="exclude", gold_reason=None, agent="include") for i in range(30)
    ]
    assert [r.key for r in adjudication_sample(rows)] == [r.key for r in adjudication_sample(rows)]
    assert len(adjudication_sample(rows)) == 12


def test_the_judge_command_writes_not_measured_without_the_cli(
    tmp_path: Path,
    papers: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate.cli import main
    from literate.eval_judge_run import JudgeReport

    monkeypatch.setattr("literate.eval_judge_run.shutil.which", lambda name: None)
    folder, result = _extracted(tmp_path, papers)
    source = tmp_path / "r.json"
    source.write_text(result.model_dump_json())
    args = ["judge", "--key", str(folder), "--result", str(source)]
    assert main(["--projects-dir", str(tmp_path / "projects"), "eval-headtohead", *args]) == 0
    report = JudgeReport.model_validate_json((tmp_path / "r.judged.json").read_text())
    assert report.judge == "none" and all(
        m.not_measured == NO_CLI for m in report.measures.values()
    )
