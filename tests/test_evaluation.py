"""The evaluation harness with the fake runtime (issue H4-5a)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from literate.core.machine import AUTO_APPROVE_ENV
from literate.evaluation import (
    CLAIM_MARKS,
    QUESTION,
    STAND_IN,
    EvalError,
    claim_rates,
    load_claim_marks,
    load_labels,
    paper_id_for,
    run_eval,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.synthesis import SynthesisOutcome
from tests.ingest.pdfgen import make_pdf
from tests.test_cli import SCOPING_OUTPUT

SENTENCES = {
    "alpha.pdf": "Alpha evaluates GPT-4 on long detective stories.",
    "beta.pdf": "Beta measures multi-step reasoning over long wiki pages.",
    "gamma.pdf": "Gamma studies weather forecasting with radar images.",
}


@pytest.fixture
def pdfs(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "papers"
    folder.mkdir()
    paths = []
    for name, sentence in SENTENCES.items():
        path = folder / name
        path.write_bytes(make_pdf([[name.split(".")[0].title() + " paper", sentence]]))
        paths.append(path)
    return paths


@pytest.fixture
def labels(tmp_path: Path) -> Path:
    path = tmp_path / "filter.yaml"
    path.write_text(
        "provisional: true\nlabels:\n"
        "  - {file: alpha.pdf, decision: include, reason: LLM evaluation}\n"
        "  - {file: beta.pdf, decision: include, reason: LLM evaluation}\n"
        "  - {file: gamma.pdf, decision: exclude, reason: not about LLMs}\n"
    )
    return path


def _script(made_up: str | None = None, q2_theme: bool = False) -> Any:
    """Answer each agent by the shape of its first message; with ``q2_theme`` the synthesis cites
    both papers for Q1 and the first for Q2, which every paper answers as not reported."""

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        if "<papers>" in first:  # synthesis
            ids = re.findall(r"^- (p-[0-9a-f]{12}) \(", first, flags=re.M)
            rqs = re.findall(r"^- (RQ\d+): ", first, flags=re.M)
            output: dict[str, Any] = {
                "overview": "Two benchmarks.",
                "questions": [
                    {
                        "question_id": "Q1",
                        "summary": "Long inputs.",
                        "themes": [{"name": "Length", "description": "Long.", "papers": ids[:1]}],
                    },
                    {"question_id": "Q2", "summary": "Unknown."},
                ],
            }
            if q2_theme:
                questions = output["questions"]
                questions[0]["themes"][0]["papers"] = list(dict.fromkeys(ids))
                questions[1]["themes"] = [
                    {"name": "Release", "description": "?", "papers": ids[:1]}
                ]
            if rqs:  # only a protocol with research questions takes answers to them
                output["research_questions"] = [
                    {"research_question_id": r, "answer": "Benchmarks with long inputs."}
                    for r in rqs
                ]
            return FakeTurn.final(output)
        if "Questions:\n" in first:  # review
            paper = first.split("Paper id: ", 1)[1].split("\n", 1)[0]
            quote = next(s for s in SENTENCES.values() if s in first)
            if made_up and paper == made_up:
                quote = "A sentence that is not in this paper at all, anywhere."
            return FakeTurn.final(
                {
                    "answers": [
                        {
                            "question_id": "Q1",
                            "found": True,
                            "answer": "a benchmark",
                            "quote": quote,
                            "page": 1,
                        },
                        {"question_id": "Q2", "found": False, "answer": ""},
                    ]
                }
            )
        if "Criteria:\n" in first:  # filter: the agent includes everything
            return FakeTurn.final(
                {
                    "checks": [
                        {"id": "I1", "verdict": "met", "reason": "An LLM."},
                        {"id": "E1", "verdict": "not_met", "reason": "English."},
                    ],
                    "reason": "Fits.",
                    "confidence": 0.8,
                }
            )
        return FakeTurn.final(SCOPING_OUTPUT)

    return script


def _runtime(made_up: str | None = None, q2_theme: bool = False) -> Any:
    return lambda tracker: FakeRuntime(_script(made_up, q2_theme), tracker)


@pytest.fixture(autouse=True)
def _auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")


def test_a_full_run_reaches_done_and_measures(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    root = tmp_path / "projects"
    result = run_eval(root, pdfs, labels, _runtime())
    assert result.reached == "done" and result.stopped is None
    assert result.papers == 3 and result.labels == 3 and result.labels_provisional
    assert result.quote_check_rate == 1.0
    assert result.quote_checks == {"exact": 2, "fuzzy": 0, "wrong_page": 0, "not_found": 0}
    assert result.filter_compared == 3 and result.filter_agreement == pytest.approx(2 / 3)
    assert result.filter_kappa == pytest.approx(0.0)  # the agent includes all: chance level
    assert result.answers_filled == pytest.approx(0.5)  # Q1 found, Q2 not reported, 2 papers
    assert set(result.wall_seconds) == {
        "scoping",
        "gather.upload",
        "gather.search",
        "gather.snowball",
        "filter",
        "review",
        "synthesis",
    }
    assert set(result.cost_by_stage) >= {"scoping", "filter", "review", "synthesis"}
    assert result.total_cost_usd == pytest.approx(sum(result.cost_by_stage.values()))
    assert result.stand_in == STAND_IN
    project = root / "eval-benchmarks"
    events = [json.loads(line) for line in (project / "events.jsonl").read_text().splitlines()]
    assert [e["stage"] for e in events if e["kind"] == "eval.skipped"] == [
        "gather.search",
        "gather.snowball",
    ]
    approvals = [e for e in events if e["kind"] == "stage.approve"]
    assert approvals and all(e["by"] == "auto" for e in approvals)
    decisions = [
        json.loads(line) for line in (project / "decisions.jsonl").read_text().splitlines()
    ]
    assert {d["by"] for d in decisions} == {STAND_IN, "filter-agent"}
    assert (project / "reports" / "prisma.json").is_file()
    claims = result.claims
    assert claims is not None and claims.claims_reason is None
    assert claims.unfound_quotes_passed and claims.unquoted_claims_passed
    # both included papers' Q1 quotes are extraction quotes; the report cites one paper once
    assert (claims.quotes, claims.quotes_not_found, claims.claims, claims.claims_unquoted) == (
        2,
        0,
        1,
        0,
    )


def test_the_claim_rates_match_a_hand_computed_case(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    # Extraction: alpha's and beta's Q1 quotes are in their papers (Q2 is not reported): 0/2 not
    # found. The report: Q1's theme cites alpha and beta, both backed by a found quote; Q2's theme
    # cites alpha, which answers Q2 as not reported, so it has no quote: 1/3 claims unquoted.
    result = run_eval(tmp_path / "projects", pdfs, labels, _runtime(q2_theme=True))
    claims = result.claims
    assert result.reached == "done" and claims is not None
    assert claims.unfound_quote_rate == 0.0 and claims.quotes == 2
    assert claims.unquoted_claim_rate == pytest.approx(1 / 3) and claims.claims == 3
    assert (claims.max_unfound_quote_rate, claims.max_unquoted_claim_rate) == CLAIM_MARKS
    assert claims.unfound_quotes_passed is True
    assert claims.unquoted_claims_passed is False  # 1/3 is over the 0.05 mark
    loose = run_eval(
        tmp_path / "projects",
        pdfs,
        labels,
        _runtime(q2_theme=True),
        slug="loose",
        claim_marks=(0.1, 0.5),
    ).claims
    assert loose is not None and loose.unquoted_claims_passed is True


def test_claim_rates_pass_or_fail_each_rate_on_its_own() -> None:
    checks = {"exact": 5, "fuzzy": 1, "wrong_page": 1, "not_found": 1}  # wrong page is found
    outcome = SynthesisOutcome(
        ok=True, stop_reason="completed", citations_checked=20, citations_untraced=1
    )
    rates = claim_rates(checks, outcome)
    assert rates.unfound_quote_rate == 0.125 and rates.unquoted_claim_rate == 0.05
    assert rates.unfound_quotes_passed is False  # 0.125 > 0.10
    assert rates.unquoted_claims_passed is True  # 0.05 is at its mark
    assert claim_rates(checks, outcome, (0.125, 0.05)).unfound_quotes_passed is True
    empty = claim_rates({}, SynthesisOutcome(ok=True, stop_reason="completed"))
    assert empty.unfound_quote_rate is None and empty.unfound_quotes_passed is None
    assert (
        empty.unquoted_claims_passed is None and empty.claims_reason == "the report cites no paper"
    )


def test_a_run_that_stops_at_review_still_reports_unfound_quotes(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    # alpha's Q1 quote is made up, so review cannot be auto-approved: 1 of 2 quotes not found
    result = run_eval(tmp_path / "projects", pdfs, labels, _runtime(paper_id_for(pdfs[0])))
    claims = result.claims
    assert result.reached == "review" and claims is not None
    assert (claims.quotes, claims.quotes_not_found, claims.unfound_quote_rate) == (2, 1, 0.5)
    assert claims.unfound_quotes_passed is False
    assert claims.unquoted_claim_rate is None and claims.unquoted_claims_passed is None
    assert claims.claims_reason == "the run stopped at review, before synthesis wrote a report"


def test_the_shipped_claim_marks_load() -> None:
    assert load_claim_marks(Path("eval/claims.yaml")) == CLAIM_MARKS


@pytest.mark.parametrize(
    "text",
    [
        "[1, 2]\n",
        "max_unfound_quote_rate: 0.1\n",
        "max_unfound_quote_rate: 0.1\nmax_unquoted_claim_rate: 2\n",
        "max_unfound_quote_rate: true\nmax_unquoted_claim_rate: 0\n",
        "a: [\n",
    ],
)
def test_bad_claim_marks_are_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "claims.yaml"
    path.write_text(text)
    with pytest.raises(EvalError, match="claim marks|must be a number"):
        load_claim_marks(path)


@pytest.mark.search_off
def test_a_full_run_with_searching_off_skips_search_on_the_upload_approval(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    root = tmp_path / "projects"
    result = run_eval(root, pdfs, labels, _runtime())
    assert result.reached == "done" and result.stopped is None
    assert {"gather.search", "gather.snowball"} <= set(result.wall_seconds)
    project = root / "eval-benchmarks"
    events = [json.loads(line) for line in (project / "events.jsonl").read_text().splitlines()]
    assert not [e for e in events if e["kind"] == "eval.skipped"]
    assert [(e["stage"], e["by"]) for e in events if e["kind"] == "gather.skipped"] == [
        ("gather.search", "auto"),
        ("gather.snowball", "auto"),
    ]


def test_a_not_found_quote_stops_the_run_at_review(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    made_up = paper_id_for(pdfs[0])
    result = run_eval(tmp_path / "projects", pdfs, labels, _runtime(made_up))
    assert result.reached == "review" and result.stopped is not None
    assert "cannot be auto-approved" in result.stopped
    assert result.quote_checks["not_found"] == 1 and result.quote_check_rate == 0.5
    assert "synthesis" not in result.cost_by_stage


def test_refusals(
    tmp_path: Path, pdfs: list[Path], labels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "projects"
    (root / "taken").mkdir(parents=True)
    with pytest.raises(EvalError, match="exists"):
        run_eval(root, pdfs, labels, _runtime(), slug="taken")
    with pytest.raises(EvalError, match="no PDFs"):
        run_eval(root, [], labels, _runtime())
    monkeypatch.delenv(AUTO_APPROVE_ENV)
    with pytest.raises(EvalError, match="LITERATE_AUTO_APPROVE=1"):
        run_eval(root, pdfs, labels, _runtime())
    assert sorted(p.name for p in root.iterdir()) == ["taken"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("labels: []\n", "non-empty 'labels' list"),
        ("labels: [{file: nope.pdf, decision: include, reason: r}]\n", "unknown file"),
        ("labels: [{decision: include, reason: r}]\n", "needs a paper or a file"),
        ("labels: [{paper: p-1, decision: include}]\n", "needs text for decision and reason"),
        ("labels: [{file: alpha.pdf, decision: maybe, reason: r}]\n", "decision must be one of"),
        ("labels: [{paper: p-999999999999, decision: include, reason: r}]\n", "not among the PDFs"),
        (
            "labels: [{file: alpha.pdf, decision: include, criterion: I1, reason: r}]\n",
            "must be 'manual'",
        ),
    ],
)
def test_bad_labels(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "labels.yaml"
    path.write_text(text)
    with pytest.raises(EvalError, match=message):
        load_labels(path, {"alpha.pdf": "p-000000000001"})


def test_literate_eval_writes_the_result(
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.cli import main

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return FakeRuntime(_script(), tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    out = tmp_path / "result.json"
    code = main(
        [
            "--projects-dir",
            str(tmp_path / "projects"),
            "eval",
            "--papers",
            str(pdfs[0].parent),
            "--labels",
            str(labels),
            "--runtime",
            "fake",
            "--out",
            str(out),
            "--claims",
            "eval/claims.yaml",
        ]
    )
    assert code == 0, capsys.readouterr().err
    data = json.loads(out.read_text())
    assert data["reached"] == "done" and data["quote_check_rate"] == 1.0
    assert data["claims"]["max_unquoted_claim_rate"] == 0.05
    printed = capsys.readouterr().out
    assert "quote_check_rate: 1.0" in printed and "unquoted_claims_passed: true" in printed


# ---- PR #104 round 1 -----------------------------------------------------------------------------


def test_invalid_scoping_output_stops_the_run(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    def runtime_for(tracker: CostTracker) -> FakeRuntime:
        return FakeRuntime(lambda messages: FakeTurn.final({"questions": []}), tracker)

    result = run_eval(tmp_path / "projects", pdfs, labels, runtime_for)
    assert result.reached == "scoping" and result.stopped is not None
    assert result.stopped.startswith("scoping: scoping failed: invalid_output")
    assert result.quote_check_rate is None and result.filter_compared == 0
    assert set(result.wall_seconds) == {"scoping"}


def test_a_budget_stop_midway_still_measures(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    def runtime_for(tracker: CostTracker) -> FakeRuntime:
        return FakeRuntime(_script(), tracker, model="gpt-4o")  # priced, unlike fake-1

    result = run_eval(tmp_path / "projects", pdfs, labels, runtime_for, budget_usd=0.05)
    assert result.reached == "review" and result.stopped is not None
    assert result.stopped.startswith("review: budget")
    assert "review: review" not in result.stopped
    assert set(result.cost_by_stage) == {"scoping", "filter"}  # what ran was measured
    assert result.filter_compared == 3 and result.total_cost_usd <= 0.05


def test_only_the_sample_and_failed_quotes_are_verified(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    root = tmp_path / "projects"
    result = run_eval(root, pdfs, labels, _runtime())
    assert result.reached == "done"
    answers = [
        json.loads(line)
        for line in (root / "eval-benchmarks" / "answers.jsonl").read_text().splitlines()
    ]
    by_stand_in = {(a["paper_id"], a["question_id"]) for a in answers if a["by"] == STAND_IN}
    # two included papers, both in the review sample (5 > 2): every answer is a sample answer
    assert len(by_stand_in) == 4


def test_a_failing_preflight_writes_nothing(tmp_path: Path, pdfs: list[Path], labels: Path) -> None:
    root = tmp_path / "projects"

    def preflight() -> None:
        raise RuntimeError("OPENAI_API_KEY is not set")

    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        run_eval(root, pdfs, labels, _runtime(), preflight=preflight)
    assert not root.exists() or list(root.iterdir()) == []


def test_a_stopped_run_writes_its_json_and_exits_1(
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.cli import main

    made_up = paper_id_for(pdfs[0])

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return FakeRuntime(_script(made_up), tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    monkeypatch.chdir(tmp_path)
    code = main(
        [
            "--projects-dir",
            str(tmp_path / "projects"),
            "eval",
            "--papers",
            str(pdfs[0].parent),
            "--labels",
            str(labels),
            "--runtime",
            "fake",
            "--slug",
            "run-1",
        ]
    )
    assert code == 1
    (written,) = (tmp_path / "eval" / "results").glob("*-run-1.json")
    assert json.loads(written.read_text())["reached"] == "review"


def test_answers_outside_the_sample_are_not_verified(tmp_path: Path, labels: Path) -> None:
    folder = tmp_path / "many"
    folder.mkdir()
    pdfs, rows = [], []
    for n in range(7):  # more included papers than the review sample of 5
        path = folder / f"p{n}.pdf"
        path.write_bytes(make_pdf([[f"Paper {n}", SENTENCES["alpha.pdf"] + f" Number {n}."]]))
        pdfs.append(path)
        rows.append(f"  - {{file: p{n}.pdf, decision: include, reason: fits}}\n")
    many = tmp_path / "many.yaml"
    many.write_text("labels:\n" + "".join(rows))
    root = tmp_path / "projects"
    result = run_eval(root, pdfs, many, _runtime())
    assert result.reached == "done"
    answers = [
        json.loads(line)
        for line in (root / "eval-benchmarks" / "answers.jsonl").read_text().splitlines()
    ]
    verified = {a["paper_id"] for a in answers if a["by"] == STAND_IN}
    assert len(verified) == 5  # the sample only: the rest have exact quotes and stand


def test_a_bad_slug_is_refused_first(tmp_path: Path, pdfs: list[Path], labels: Path) -> None:
    with pytest.raises(EvalError, match="slug"):
        run_eval(tmp_path / "projects", pdfs, labels, _runtime(), slug="../outside")


@pytest.mark.parametrize(
    ("stop_reason", "reason", "expected"),
    [
        ("unanswered", "unanswered: 6 of 8", "unanswered: 6 of 8"),
        ("budget", "the run would pass $1", "budget: the run would pass $1"),
        ("invalid_output", None, "invalid_output"),
    ],
)
def test_a_stop_reason_is_labelled_once(
    stop_reason: str, reason: str | None, expected: str
) -> None:
    from literate.evaluation import _labelled

    assert _labelled(stop_reason, reason) == expected


# ---- a fixed protocol (H6-9) -------------------------------------------------------------------

FIXED = f"""provisional: true
review_question: {QUESTION}
questions:
- id: Q1
  text: Which benchmark is used?
  answer_type: text
- id: Q2
  text: Which metric is reported?
  answer_type: text
inclusion:
- id: I1
  text: Evaluates a fixed-protocol language model.
exclusion:
- id: E1
  text: Fixed-protocol exclusion for other topics.
"""


def test_a_fixed_protocol_replaces_the_draft_and_the_draft_is_reported(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    from literate.core.protocol import protocol_from_yaml

    fixed = tmp_path / "protocol.yaml"
    fixed.write_text(FIXED)
    root = tmp_path / "projects"
    result = run_eval(root, pdfs, labels, _runtime(), protocol=fixed)
    assert result.reached == "done" and result.protocol == f"fixed:{fixed} (provisional)"
    project = root / "eval-benchmarks"
    adopted = protocol_from_yaml((project / "protocol" / "questions.v002.yaml").read_text())
    assert [c.text for c in adopted.inclusion] == ["Evaluates a fixed-protocol language model."]
    draft = protocol_from_yaml((project / "protocol" / "questions.v001.yaml").read_text())
    assert result.drafted_criteria == [
        f"{c.id}: {c.text}" for c in (*draft.inclusion, *draft.exclusion)
    ]
    assert result.drafted_criteria and "fixed-protocol" not in " ".join(result.drafted_criteria)
    events = [json.loads(line) for line in (project / "events.jsonl").read_text().splitlines()]
    (edited,) = [e for e in events if e["kind"] == "protocol.edited"]
    assert edited["by"] == STAND_IN and edited["data"]["version"] == 2
    meta = yaml.safe_load((project / "project.yaml").read_text())
    assert meta["protocol_version"] == 2  # the fixed protocol is the adopted one


def test_without_a_protocol_the_draft_is_used(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    result = run_eval(tmp_path / "projects", pdfs, labels, _runtime())
    assert result.protocol == "drafted" and result.drafted_criteria


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("provisional: true\nreview_question: Only a question?\n", "not a valid protocol"),
        ("- a list\n", "must be a protocol mapping"),
        ("key: [unclosed\n", "cannot read the protocol"),
        ('provisional: "false"\nreview_question: Q?\n', "provisional must be true or false"),
    ],
)
def test_a_bad_protocol_file_is_refused_before_anything_is_written(
    tmp_path: Path, pdfs: list[Path], labels: Path, text: str, message: str
) -> None:
    bad = tmp_path / "protocol.yaml"
    bad.write_text(text)
    root = tmp_path / "projects"
    with pytest.raises(EvalError, match=message):
        run_eval(root, pdfs, labels, _runtime(), protocol=bad)
    assert not (root / "eval-benchmarks").exists()


def test_a_protocol_asking_another_question_is_refused(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    other = tmp_path / "protocol.yaml"
    other.write_text(FIXED.replace(QUESTION, "A different question?"))
    root = tmp_path / "projects"
    with pytest.raises(EvalError, match="must be the same question"):
        run_eval(root, pdfs, labels, _runtime(), protocol=other)
    assert not (root / "eval-benchmarks").exists()


def test_literate_eval_passes_the_protocol(
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.cli import main

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return FakeRuntime(_script(), tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    fixed = tmp_path / "protocol.yaml"
    fixed.write_text(FIXED)
    out = tmp_path / "result.json"
    argv = ["--projects-dir", str(tmp_path / "projects"), "eval", "--papers", str(pdfs[0].parent)]
    argv += ["--labels", str(labels), "--protocol", str(fixed), "--runtime", "fake"]
    assert main([*argv, "--out", str(out)]) == 0, capsys.readouterr().err
    assert json.loads(out.read_text())["protocol"] == f"fixed:{fixed} (provisional)"


def test_the_shipped_eval_protocol_fits_the_labels() -> None:
    import yaml

    from literate.core.protocol import protocol_from_yaml
    from literate.evaluation import load_protocol

    root = Path(__file__).resolve().parents[1]
    text, provisional = load_protocol(root / "eval" / "protocol.yaml")
    protocol = protocol_from_yaml(text)
    assert provisional and protocol.review_question == QUESTION
    for question in protocol.questions:
        if question.answer_type == "category":
            assert any(c.casefold() == "other" for c in question.categories), question.id
    labels = yaml.safe_load((root / "eval" / "labels" / "filter.yaml").read_text())["labels"]
    excluded = [row for row in labels if row["decision"] == "exclude"]
    assert [row["file"] for row in excluded] == ["IEEE_IV_2026.pdf"]
    assert "does not evaluate LLMs" in excluded[0]["reason"]
    (e1,) = [c for c in protocol.exclusion if c.id == "E1"]
    assert "does not evaluate language models" in e1.text


def test_parity_differences_between_two_runs(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    from literate.evaluation import RATE_NOISE, parity_differences

    run = run_eval(tmp_path / "projects", pdfs, labels, _runtime())
    assert parity_differences(run, run) == []
    assert parity_differences(run, run, noise={}) == []
    # within noise: a rate may move by as much as its noise
    near = run.model_copy(update={"quote_check_rate": 1.0 - RATE_NOISE["quote_check_rate"]})
    assert parity_differences(run, near) == []
    assert parity_differences(run, near, noise={}) == [
        "quote_check_rate: 1.0 and 0.8 (more than 0.0 apart)"
    ]
    far = run.model_copy(update={"quote_check_rate": 0.5, "answers_filled": 0.2})
    assert parity_differences(run, far) == [
        "quote_check_rate: 1.0 and 0.5 (more than 0.2 apart)",
        f"answers_filled: {run.answers_filled!r} and 0.2 (more than 0.1 apart)",
    ]
    # a count never has noise, and a rate only one run has is a difference
    other = run.model_copy(
        update={"papers": 2, "reached": "review", "stopped": "review: x", "filter_agreement": None}
    )
    assert parity_differences(run, other) == [
        "papers: 3 and 2",
        "reached: 'done' and 'review'",
        f"filter_agreement: {run.filter_agreement!r} and None (more than 0.23 apart)",
    ]
    # the words of a stop name the papers a model got wrong: only where the run got to counts
    stopped = run.model_copy(update={"stopped": "review: quotes not found (p-1)"})
    assert (
        parity_differences(stopped, stopped.model_copy(update={"stopped": "review: (p-2)"})) == []
    )
    # two runs that measured nothing show no parity
    empty = run.model_copy(
        update={"quote_check_rate": None, "filter_agreement": None, "answers_filled": None}
    )
    assert parity_differences(empty, empty) == [
        "quote_check_rate: neither run measured it",
        "filter_agreement: neither run measured it",
        "answers_filled: neither run measured it",
    ]
    # costs and wall times are not compared: they differ between any two runs
    assert parity_differences(run, run.model_copy(update={"total_cost_usd": 9.0})) == []


def test_another_store_is_asked_whether_the_slug_is_taken(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    from literate.core.store import ProjectStore

    root = tmp_path / "projects"
    run_eval(root, pdfs, labels, _runtime(), store_type=ProjectStore, slug="one")
    with pytest.raises(EvalError, match="'one' exists"):
        run_eval(root, pdfs, labels, _runtime(), store_type=ProjectStore, slug="one")
