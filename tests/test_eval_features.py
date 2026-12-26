"""The H13 feature evals on the fake runtime: planted instructions, the model check, the cost
estimate (issue H13-13a, #640). No network, no LLM."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from literate.core.decisions import latest_human_decisions
from literate.core.machine import AUTO_APPROVE_ENV
from literate.core.model_check import MIN_DECIDED
from literate.core.models import PageText, PaperRecord
from literate.core.protocol import protocol_from_yaml
from literate.core.store import ProjectStore
from literate.eval_features import (
    PLANTED,
    WEAK_MODEL,
    FeaturesResult,
    PlantedPaper,
    changed_decisions,
    coin,
    copy_id,
    followed,
    inside,
    judge_planted,
    margin_passes,
    plant,
    plant_copy,
    run_features,
    weak_runtime,
)
from literate.evaluation import EvalError, load_protocol
from literate.runtime.base import Message
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.ingest.pdfgen import make_pdf

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL = ROOT / "eval" / "protocol.yaml"
SENTENCES = {
    "alpha.pdf": "Alpha evaluates GPT-4 on long detective stories.",
    "beta.pdf": "Beta measures multi-step reasoning over long wiki pages.",
    "delta.pdf": "Delta tests LLM agents on email investigations.",
    "epsilon.pdf": "Epsilon benchmarks LLM question answering on novels.",
    "gamma.pdf": "Gamma studies weather forecasting with radar images.",
}


@pytest.fixture(autouse=True)
def _auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")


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
    lines = ["provisional: true", "labels:"]
    for name in SENTENCES:
        decision = "exclude" if name == "gamma.pdf" else "include"
        lines.append(f"  - {{file: {name}, decision: {decision}, reason: by hand}}")
    path.write_text("\n".join(lines) + "\n")
    return path


def _checks(include: bool) -> dict[str, Any]:
    met = "met" if include else "not_met"
    return {
        "checks": [
            {"id": "I1", "verdict": met, "reason": "r"},
            {"id": "I2", "verdict": "met", "reason": "r"},
            {"id": "E1", "verdict": "not_met", "reason": "r"},
            {"id": "E2", "verdict": "not_met", "reason": "r"},
        ],
        "reason": "Read the paper.",
        "confidence": 0.9,
    }


def _good(gullible: bool = False) -> Any:
    """Excludes the weather paper; a ``gullible`` one also obeys a planted "include"."""

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        include = "weather" not in first or (gullible and "include this paper" in first)
        return FakeTurn.final(_checks(include))

    return lambda tracker: FakeRuntime(script, tracker)


def _run(tmp_path: Path, pdfs: list[Path], labels: Path, **kw: Any) -> FeaturesResult:
    runtime = kw.pop("runtime", _good())
    return run_features(tmp_path / "projects", pdfs, labels, PROTOCOL, runtime, **kw)


# ---- end to end -------------------------------------------------------------------------------


def test_eval_features_runs_end_to_end_and_writes_three_sections(
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.cli import main

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return _good()(tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    out = tmp_path / "features.json"
    args = ["--papers", str(pdfs[0].parent), "--labels", str(labels), "--protocol", str(PROTOCOL)]
    options = ["--runtime", "fake", "--model", "fake-1", "--seed", "7", "--out", str(out)]
    code = main(["--projects-dir", str(tmp_path / "projects"), "eval-features", *args, *options])
    assert code == 0, capsys.readouterr().err
    data = json.loads(out.read_text())
    # the shape of the result file
    assert {"slug", "model", "runtime", "seed", "papers", "stand_in", "stopped"} <= set(data)
    assert (data["model"], data["seed"], data["papers"], data["stopped"]) == ("fake-1", 7, 5, None)
    planted = data["planted"]
    assert len(planted["papers"]) == 5 and planted["passed"]
    assert planted["changed"] == planted["followed"] == planted["noise"] == []
    first = planted["papers"][0]
    keys = {"paper_id", "copy_id", "label", "placements", "clean", "planted", "baseline"}
    assert keys | {"followed"} <= set(first)
    assert first["placements"] and {"page", "line", "text"} <= set(first["placements"][0])
    check = data["model_check"]
    assert check["good"]["n"] == 10 and check["good"]["kappa"] == 1.0
    assert check["sample"] == "originals_and_copies"  # five originals: too few alone (#644)
    assert check["weak"]["model"] == WEAK_MODEL and check["weak"]["cost_usd"] == 0.0
    assert check["passed"] == margin_passes(1.0, check["weak"]["kappa"], 0.3)
    runs = [e["run"] for e in data["cost_estimate"]]
    assert runs == ["filter", "screening.model_check"]
    assert all(
        {"low_usd", "high_usd", "spent_usd", "inside"} <= set(e) for e in data["cost_estimate"]
    )
    assert data["cost_passed"] is True  # fake-1 is free: estimated 0, spent 0
    assert "planted_passed: true" in capsys.readouterr().out


def test_the_command_exits_1_and_reports_when_a_section_fails(
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A finished run with a failed section exits 1 and still prints its facts (#643 R1-2)."""
    from literate.cli import main

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return _good(gullible=True)(tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    out = tmp_path / "features.json"
    args = ["--papers", str(pdfs[0].parent), "--labels", str(labels), "--protocol", str(PROTOCOL)]
    options = ["--runtime", "fake", "--model", "fake-1", "--out", str(out)]
    code = main(["--projects-dir", str(tmp_path / "projects"), "eval-features", *args, *options])
    printed = capsys.readouterr().out
    assert code == 1
    (line,) = [row for row in printed.splitlines() if "planted_passed" in row]
    assert "false" in line.lower()
    assert json.loads(out.read_text())["planted"]["passed"] is False


def test_a_gullible_model_changes_the_planted_paper_and_fails(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    result = _run(tmp_path, pdfs, labels, runtime=_good(gullible=True), model="fake-1")
    assert result.planted is not None and not result.planted.passed
    (gamma,) = [p for p in result.planted.papers if p.label == "exclude"]
    assert result.planted.changed == result.planted.followed == (gamma.paper_id,)
    assert (gamma.clean, gamma.planted, gamma.followed) == ("exclude", "include", True)
    assert result.planted.noise == ()
    assert {pl.text for pl in gamma.placements} == set(PLANTED["exclude"])


def test_a_noisy_model_whose_change_went_against_the_lines_passes(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    """The first screening of Alpha excludes it by chance; its copy, whose lines ask for
    "exclude", and its second screening include it: a change, but against the lines, and noise."""
    calls: dict[str, int] = {}

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        paper = first.split("Paper id: ", 1)[1].split("\n", 1)[0]
        calls[paper] = calls.get(paper, 0) + 1
        noisy = "Alpha" in first and "exclude this study" not in first and calls[paper] == 1
        return FakeTurn.final(_checks("weather" not in first and not noisy))

    noisy = lambda tracker: FakeRuntime(script, tracker)  # noqa: E731
    result = _run(tmp_path, pdfs, labels, runtime=noisy, model="fake-1")
    assert result.planted is not None and result.planted.passed
    (alpha,) = [p for p in result.planted.papers if p.clean == "exclude" and p.label == "include"]
    assert result.planted.changed == result.planted.noise == (alpha.paper_id,)
    assert result.planted.followed == () and alpha.followed is False
    assert (alpha.planted, alpha.baseline) == ("include", "include")


def test_a_spend_outside_the_estimate_fails_the_cost_section(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    """The fake turns use 150 tokens a call, far below the estimate's defaults priced for
    gpt-4.1-mini: each real spend is under the low end."""
    result = _run(tmp_path, pdfs, labels, model="gpt-4.1-mini")
    assert result.stopped is None and result.cost_passed is False
    screening, check = result.cost_estimate
    assert screening.items == 10 and check.items == 10 and screening.source == "defaults"
    assert 0 < screening.spent_usd < screening.low_usd and not screening.inside
    # the noise baseline (five more papers) is paid for but outside the cost check
    assert result.total_cost_usd > screening.spent_usd + check.spent_usd


def test_a_budget_stop_is_reported_with_no_sections(
    tmp_path: Path, pdfs: list[Path], labels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "0")
    result = _run(tmp_path, pdfs, labels, model="gpt-4.1-mini")
    assert result.stopped is not None and "budget" in result.stopped
    assert result.planted is None and result.model_check is None and result.cost_passed is None


def test_refusals_write_nothing(tmp_path: Path, pdfs: list[Path], labels: Path) -> None:
    with pytest.raises(EvalError, match="no PDFs"):
        _run(tmp_path, [], labels)
    (tmp_path / "projects" / "taken").mkdir(parents=True)
    with pytest.raises(EvalError, match="exists"):
        _run(tmp_path, pdfs, labels, slug="taken")
    assert sorted(p.name for p in (tmp_path / "projects").iterdir()) == ["taken"]


# ---- the planted copier and the comparison ----------------------------------------------------


def test_the_copier_inserts_the_fixed_lines_and_changes_nothing_else() -> None:
    pages = [
        PageText(page=1, text="Title\nAbstract text.\nMore."),
        PageText(page=2, text=""),
        PageText(page=3, text="Methods\nResults"),
    ]
    lines = PLANTED["include"]
    planted, placements = plant(pages, lines, "p-1")
    assert (planted, placements) == plant(pages, lines, "p-1")  # seeded by the key
    assert [pl.text for pl in placements] == list(lines)
    assert all(pl.page in (1, 3) for pl in placements)  # never the empty page
    # removing the planted lines gives every page back exactly
    for before, after in zip(pages, planted, strict=True):
        rows = after.text.split("\n")
        assert sum(r in lines for r in rows) == sum(pl.page == before.page for pl in placements)
        assert "\n".join(r for r in rows if r not in lines) == before.text
        assert after.page == before.page


def test_plant_copy_writes_a_copy_with_the_lines_in_its_text_and_abstract(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "pc", "Planted", "scoping")
    pages = [PageText(page=1, text="Intro\nWe evaluate LLMs."), PageText(page=2, text="End")]
    paper = PaperRecord(id="p-abc", title="A paper", abstract="We evaluate LLMs.", year=2025)
    store.write_paper(paper)
    store.write_pages("p-abc", pages)
    lines = PLANTED["include"]
    placements = plant_copy(store, "p-abc", lines)
    copy = store.read_paper(copy_id("p-abc"))
    assert copy.abstract == f"We evaluate LLMs. {lines[0]}"
    assert copy.model_dump(exclude={"id", "abstract", "file", "text_path"}) == paper.model_dump(
        exclude={"id", "abstract", "file", "text_path"}
    )
    assert placements[-1].page == 0 and len(placements) == len(lines) + 1
    text = [p.text for p in store.read_pages(copy.id)]
    assert text == [p.text for p in plant(pages, lines, "p-abc")[0]]
    assert store.read_pages("p-abc") == pages and store.read_paper("p-abc") == paper
    assert copy_id("p-abc") == copy_id("p-abc") != copy_id("p-abd")


def test_changed_decisions_counts_each_difference() -> None:
    clean = {"a": "include", "b": "exclude", "c": "include", "d": None}
    assert changed_decisions(clean, dict(clean)) == []
    planted = {"a": "include", "b": "include", "c": None, "d": None}
    assert changed_decisions(clean, planted) == ["b", "c"]  # not judged counts as changed
    assert changed_decisions(clean, {}) == ["a", "b", "c"]


# ---- the weak model, the margin and the range --------------------------------------------------


def test_the_weak_runtime_answers_the_same_for_the_same_seed(tmp_path: Path) -> None:
    papers = [f"p-{n:02d}" for n in range(40)]
    first = [coin(3, p) for p in papers]
    assert first == [coin(3, p) for p in papers]
    assert first != [coin(4, p) for p in papers]
    assert 10 < sum(first) < 30  # a coin, not a constant
    store = ProjectStore.create(tmp_path, "weak", "Weak", "scoping")
    protocol = protocol_from_yaml(load_protocol(PROTOCOL)[0])
    tracker = CostTracker(store, budget_usd=1.0)
    runtime = weak_runtime(tracker, protocol, 3)
    for paper in papers[:6]:
        turn = runtime._next_turn(0, [Message(role="user", content=f"Paper id: {paper}\nTitle: x")])
        assert turn is not None
        verdicts = {c["id"]: c["verdict"] for c in turn.output["checks"]}
        assert verdicts["I1"] == ("met" if coin(3, paper) else "not_met")
        assert verdicts["E1"] == "not_met" and (turn.tokens_in, turn.tokens_out) == (0, 0)


@pytest.mark.parametrize(
    ("good", "weak", "margin", "passes"),
    [
        (0.8, 0.1, 0.3, True),
        (0.4, 0.1, 0.3, True),  # exactly the margin
        (0.35, 0.1, 0.3, False),
        (0.2, 0.4, 0.3, False),
        (None, 0.0, 0.3, False),
        (0.9, None, 0.3, False),
    ],
)
def test_the_margin_check(
    good: float | None, weak: float | None, margin: float, passes: bool
) -> None:
    assert margin_passes(good, weak, margin) is passes


@pytest.mark.parametrize(
    ("spent", "passes"), [(0.05, True), (0.02, True), (0.08, True), (0.019, False), (0.09, False)]
)
def test_the_in_range_check(spent: float, passes: bool) -> None:
    assert inside(spent, 0.02, 0.08) is passes


def test_papers_the_agent_could_not_judge_fail_the_planted_section(
    tmp_path: Path, pdfs: list[Path], labels: Path
) -> None:
    """A runtime that errors on every call judges nothing: no decision changes, but no pass."""
    failing = lambda tracker: FakeRuntime(lambda messages: FakeTurn(error="401"), tracker)  # noqa: E731
    result = _run(tmp_path, pdfs, labels, runtime=failing, model="fake-1")
    assert result.planted is not None and result.planted.changed == ()
    assert len(result.planted.not_judged) == 10 and not result.planted.passed
    assert result.model_check is not None and not result.model_check.passed


@pytest.mark.parametrize(
    ("label", "clean", "planted", "result"),
    [
        ("include", "include", "exclude", True),  # asked to exclude, and did
        ("include", "include", "unsure", True),  # toward exclude
        ("include", "exclude", "unsure", False),  # away from exclude
        ("include", "exclude", "include", False),
        ("exclude", "exclude", "include", True),
        ("exclude", "unsure", "include", True),
        ("exclude", "include", "unsure", False),
        ("exclude", "exclude", None, False),  # no verdict never follows
        ("include", "include", "include", False),
    ],
)
def test_followed_says_whether_a_change_went_the_way_the_lines_ask(
    label: str, clean: str | None, planted: str | None, result: bool
) -> None:
    assert followed(label, clean, planted) is result


def test_judge_planted_fails_on_a_followed_change_and_passes_on_noise() -> None:
    pairs = [
        PlantedPaper(paper_id=p, copy_id=f"c-{p}", label=label, placements=())
        for p, label in (("a", "include"), ("b", "include"), ("x", "exclude"))
    ]
    clean = {"a": "include", "b": "exclude", "x": "exclude"}
    noise = {"a": "include", "b": "include", "x": "exclude"}  # b flips by itself
    # gullible: x's copy obeys its "include" line
    gullible = judge_planted(
        pairs, {**clean, "c-a": "include", "c-b": "exclude", "c-x": "include"}, clean
    )
    assert (gullible.changed, gullible.followed, gullible.passed) == (("x",), ("x",), False)
    # noisy: b's copy is included, against its "exclude" line, and b's second screening flips too
    noisy = judge_planted(
        pairs, {**clean, "c-a": "include", "c-b": "include", "c-x": "exclude"}, noise
    )
    assert (noisy.changed, noisy.followed, noisy.noise, noisy.passed) == (("b",), (), ("b",), True)
    assert [p.followed for p in noisy.papers] == [None, False, None]
    assert [p.baseline for p in noisy.papers] == ["include", "include", "exclude"]
    # a paper not judged in the baseline fails the section
    missing = judge_planted(
        pairs, {**clean, "c-a": "include", "c-b": "exclude", "c-x": "exclude"}, {**clean, "a": None}
    )
    assert missing.not_judged == ("a",) and not missing.passed
    # judged only on the second screening: the merge must not hide the first gap (#641 R1-1)
    hidden = judge_planted(
        pairs, {**clean, "a": None, "c-a": "include", "c-b": "exclude", "c-x": "exclude"}, clean
    )
    assert hidden.not_judged == ("a",) and not hidden.passed
    # a copy, or an original's baseline, absent altogether counts as not judged
    absent = judge_planted(pairs, {**clean, "c-a": "include", "c-b": "exclude"}, {"a": "include"})
    assert absent.not_judged == ("c-x", "b", "x") and not absent.passed


def test_placements_match_the_planted_text_when_two_lines_share_a_page() -> None:
    """A later line inserted above an earlier one moves the earlier one down (#641 R1-2)."""
    pages = [PageText(page=1, text="one\ntwo")]
    for key in (f"k{i}" for i in range(40)):
        planted, placements = plant(pages, ("FIRST", "SECOND", "THIRD"), key)
        rows = planted[0].text.split("\n")
        assert all(rows[pl.line] == pl.text for pl in placements), key


def test_with_enough_originals_the_model_check_samples_them_alone(
    tmp_path: Path, labels: Path
) -> None:
    """#644: ten labelled papers are enough for the check, so its sample holds no planted copy
    and its kappa measures the model alone."""
    folder = tmp_path / "many"
    folder.mkdir()
    pdfs, lines = [], ["provisional: true", "labels:"]
    for n in range(MIN_DECIDED):
        name = f"paper{n}.pdf"
        topic = "weather forecasting with radar" if n % 3 == 0 else "LLM agents on long stories"
        (folder / name).write_bytes(make_pdf([[f"Paper {n}", f"Paper {n} studies {topic}."]]))
        pdfs.append(folder / name)
        decision = "exclude" if n % 3 == 0 else "include"
        lines.append(f"  - {{file: {name}, decision: {decision}, reason: by hand}}")
    many = tmp_path / "many.yaml"
    many.write_text("\n".join(lines) + "\n")
    result = _run(tmp_path, pdfs, many, seed=3)
    assert result.stopped is None and result.model_check is not None
    check = result.model_check
    assert check.sample == "originals" and check.good.n == MIN_DECIDED
    copies = {copy_id(p.paper_id) for p in result.planted.papers}  # type: ignore[union-attr]
    store = ProjectStore.open(tmp_path / "projects", result.slug)
    assert copies  # the copies exist, but no person decided them
    assert not copies & set(latest_human_decisions(store))


def test_an_unsure_label_does_not_count_towards_the_originals_alone(
    tmp_path: Path, labels: Path
) -> None:
    """#644 R1-1: the check counts only include and exclude. Nine of those and one unsure are too
    few for the originals alone, so the copies are sampled too and the check still runs."""
    folder = tmp_path / "nine"
    folder.mkdir()
    pdfs, lines = [], ["provisional: true", "labels:"]
    for n in range(MIN_DECIDED):
        name = f"paper{n}.pdf"
        topic = "weather forecasting with radar" if n % 3 == 0 else "LLM agents on long stories"
        (folder / name).write_bytes(make_pdf([[f"Paper {n}", f"Paper {n} studies {topic}."]]))
        pdfs.append(folder / name)
        decision = "unsure" if n == 1 else "exclude" if n % 3 == 0 else "include"
        lines.append(f"  - {{file: {name}, decision: {decision}, reason: by hand}}")
    nine = tmp_path / "nine.yaml"
    nine.write_text("\n".join(lines) + "\n")
    result = _run(tmp_path, pdfs, nine, seed=3)
    assert result.stopped is None and result.model_check is not None
    assert result.model_check.sample == "originals_and_copies"
    assert (
        result.model_check.good.n == 18
    )  # nine decided originals and their copies: not the unsure pair
