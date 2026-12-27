"""The head-to-head eval's answer keys and screening scores on a fixture key (#924). No network,
no LLM."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from literate.core.machine import AUTO_APPROVE_ENV
from literate.eval_headtohead import (
    HeadToHeadResult,
    Judged,
    PapersFile,
    RepeatedResult,
    Screening,
    combined,
    load_key,
    run_repeated,
    run_screen,
    screen_scores,
    spread,
    wilson,
)
from literate.evaluation import EvalError
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.ingest.pdfgen import make_pdf
from tests.test_cli import SCOPING_OUTPUT

KEY = Path(__file__).parent / "fixtures" / "headtohead" / "tiny"
GOLD = {"alpha": "include", "beta": "include", "gamma": "exclude", "delta": "exclude"}
# the fake agents' scripted decisions on each paper, at title/abstract and at full text
TA = {"alpha": "include", "beta": "include", "gamma": "unsure", "delta": "exclude"}
FT = {"alpha": "include", "beta": "exclude", "gamma": "exclude", "delta": "include"}
VERDICTS = {
    "include": ("met", "not_met"),
    "exclude": ("not_met", "not_met"),
    "unsure": ("unclear", "not_met"),
}


@pytest.fixture(autouse=True)
def _auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")


@pytest.fixture
def papers(tmp_path: Path) -> Path:
    """The fixture key's PDFs, made the way its ``papers.yaml`` says."""
    folder = tmp_path / "pdfs"
    folder.mkdir()
    listed = yaml.safe_load((KEY / "papers.yaml").read_text())["papers"]
    for p in listed:
        stem = p["file"].removesuffix(".pdf")
        (folder / p["file"]).write_bytes(make_pdf([[p["title"], f"Study text of {stem}."]]))
    return folder


def _script(messages: list[Any]) -> FakeTurn:
    """Scoping's draft, or the filter or full-text agent's verdicts on the paper named in it."""
    first = messages[0].content
    if "Criteria:\n" not in first:
        return FakeTurn.final({**SCOPING_OUTPUT, "outcomes": [{"name": "Recall"}]})
    paper = next(k for k in GOLD if f"Study text of {k}." in first or k.title() in first)
    decision = (FT if "Full text:" in first else TA)[paper]
    met, ex = VERDICTS[decision]
    checks = [
        {"id": "I1", "verdict": met, "reason": "r"},
        {"id": "E1", "verdict": ex, "reason": "r"},
    ]
    out = {"checks": checks, "reason": "r", "confidence": 0.9}
    return FakeTurn.final({**out, "other_reason": None} if "Full text:" in first else out)


def _runtime(tracker: Any) -> FakeRuntime:
    return FakeRuntime(_script, tracker)


def test_the_loader_reads_the_fixture_key(papers: Path) -> None:
    key = load_key(KEY, papers)
    assert key.name == "tiny" and key.licence.startswith("CC0")
    assert {p.key: p.decision for p in key.papers} == GOLD
    assert "sleep loss" in key.protocol and [f.name for f in key.files] == [
        f"{k}.pdf" for k in GOLD
    ]


def test_the_loader_refuses_a_changed_or_missing_pdf(papers: Path) -> None:
    (papers / "gamma.pdf").write_bytes(make_pdf([["Gamma, another version"]]))
    with pytest.raises(EvalError, match="paper gamma: the checksum"):
        load_key(KEY, papers)
    (papers / "gamma.pdf").unlink()
    with pytest.raises(EvalError, match="paper gamma: .*missing"):
        load_key(KEY, papers)


def test_the_loader_refuses_a_bad_key(tmp_path: Path, papers: Path) -> None:
    bad = tmp_path / "bad"
    shutil.copytree(KEY, bad)
    data = yaml.safe_load((bad / "papers.yaml").read_text())
    data["papers"][1]["key"] = "alpha"
    (bad / "papers.yaml").write_text(yaml.safe_dump(data))
    with pytest.raises(EvalError, match="alpha are repeated"):
        load_key(bad, papers)
    data["papers"][1]["decision"] = "maybe"
    (bad / "papers.yaml").write_text(yaml.safe_dump(data))
    with pytest.raises(EvalError, match="cannot read the answer key"):
        load_key(bad, papers)


def _rows(agent: dict[str, str | None]) -> list[Judged]:
    return [Judged(key=k, gold=g, gold_reason=f"r-{k}", agent=agent[k]) for k, g in GOLD.items()]  # type: ignore[arg-type]


def test_the_screening_scores_match_a_hand_computed_case() -> None:
    """Title/abstract: alpha and beta (included) kept: tp 2, fn 0; gamma (excluded) unsure, so
    kept: fp 1; delta excluded: tn 1. Recall 2/2, specificity 1/2, precision 2/3. Observed
    agreement 3/4; chance ((2)(3) + (2)(1)) / 16 = 1/2; kappa (3/4 - 1/2) / (1/2) = 1/2.
    PABAK 2(3/4) - 1 = 1/2; MCC (2*1 - 1*0) / sqrt(3*2*2*1) = 0.577."""
    s = screen_scores(_rows(TA))
    assert s is not None
    assert (s.papers, s.tp, s.fn, s.fp, s.tn, s.unsure, s.undecided) == (4, 2, 0, 1, 1, 1, 0)
    assert (s.recall, s.specificity, s.precision) == (1.0, 0.5, 0.667)
    assert (s.kappa, s.pabak, s.mcc) == (0.5, 0.5, 0.577)
    # Wilson, 2 of 2: (1 + 1.96²/4 ± 1.96·sqrt(1.96²/16)) / (1 + 1.96²/2) = (0.342, 1.0)
    assert s.recall_ci95 == (0.342, 1.0) and s.specificity_ci95 == wilson(1, 2)
    assert s.missed == () and s.false_includes == ("gamma",)
    assert s.false_includes_by_gold_reason == {"r-gamma": 1}
    undecided = screen_scores(_rows({**TA, "beta": None, "delta": None}))
    assert undecided is not None and (undecided.tn, undecided.fp, undecided.undecided) == (0, 2, 2)
    assert screen_scores([]) is None and wilson(0, 0) is None


def test_full_text_and_combined_scores_match_a_hand_computed_case() -> None:
    """Full text: alpha kept, beta dropped, gamma dropped, delta kept: tp 1, fn 1, fp 1, tn 1,
    kappa 0. Combined: delta was dropped at title/abstract, so excluded: tp 1, fn 1, fp 0, tn 2;
    observed 3/4, chance ((2)(1) + (2)(3)) / 16 = 1/2, kappa 1/2."""
    ft, comb = screen_scores(_rows(FT)), screen_scores(combined(_rows(TA), _rows(FT)))
    assert ft is not None and comb is not None
    assert (ft.tp, ft.fn, ft.fp, ft.tn, ft.kappa) == (1, 1, 1, 1, 0.0)
    assert (comb.tp, comb.fn, comb.fp, comb.tn) == (1, 1, 0, 2)
    assert (comb.recall, comb.specificity, comb.kappa) == (0.5, 1.0, 0.5)


def test_combined_covers_every_paper_screened_first() -> None:
    """#924 review: a paper dropped at title/abstract with no full-text row is still excluded,
    a kept one without a full-text decision stays undecided, and a stray full-text row is
    refused."""
    ft = [r for r in _rows(FT) if r.key not in ("delta", "beta")]
    rows = {r.key: r.agent for r in combined(_rows(TA), ft)}
    assert rows == {"alpha": "include", "beta": None, "gamma": "exclude", "delta": "exclude"}
    with pytest.raises(ValueError, match="not screened first"):
        combined(_rows(TA)[:2], _rows(FT))


def test_a_path_in_the_key_is_refused(tmp_path: Path, papers: Path) -> None:
    key = tmp_path / "key"
    shutil.copytree(KEY, key)
    listed = yaml.safe_load((key / "papers.yaml").read_text())
    listed["papers"][0]["file"] = "../escape.pdf"
    (key / "papers.yaml").write_text(yaml.safe_dump(listed))
    with pytest.raises(EvalError, match="not a bare file name"):
        load_key(key, papers)


def test_combined_excludes_what_title_abstract_dropped() -> None:
    rows = combined(_rows(TA), _rows(FT))
    assert {r.key: r.agent for r in rows} == {**FT, "delta": "exclude"}


def _expected_ft_and_combined(result: HeadToHeadResult) -> None:
    """Full text: alpha kept, beta dropped, gamma dropped, delta kept: tp 1, fn 1, fp 1, tn 1,
    kappa 0. Combined: delta was dropped at title/abstract, so excluded: tp 1, fn 1, fp 0, tn 2;
    observed 3/4, chance ((2)(1) + (2)(3)) / 16 = 1/2, kappa 1/2."""
    ft, comb = result.screening.full_text, result.screening.combined
    assert ft is not None and comb is not None
    assert (ft.tp, ft.fn, ft.fp, ft.tn, ft.kappa) == (1, 1, 1, 1, 0.0)
    assert (comb.tp, comb.fn, comb.fp, comb.tn) == (1, 1, 0, 2)
    assert (comb.recall, comb.specificity, comb.kappa) == (0.5, 1.0, 0.5)


def test_the_screen_driver_runs_end_to_end_on_the_fake_runtime(
    tmp_path: Path, papers: Path
) -> None:
    root = tmp_path / "projects"
    result = run_screen(root, KEY, papers, _runtime, slug="h2h-tiny", model="fake-1")
    assert result.stopped is None, result.stopped
    assert result.reached == "filter.fulltext" and result.papers == 4
    assert (result.included, result.excluded) == (2, 2)
    assert {r.key: r.agent for r in result.title_abstract} == TA
    assert {r.key: r.agent for r in result.full_text} == FT
    ta = result.screening.title_abstract
    assert ta is not None and (ta.tp, ta.fn, ta.fp, ta.tn, ta.kappa) == (2, 0, 1, 1, 0.5)
    _expected_ft_and_combined(result)
    assert [e.run for e in result.cost_estimate] == ["scoping", "filter", "filter.fulltext"]
    assert [e.items for e in result.cost_estimate] == [1, 4, 4]
    assert (root / "h2h-tiny").is_dir()
    assert result.adjudicated == 2  # gamma (unsure) and delta (exclude) against "include"


def test_a_run_above_max_usd_refuses_and_writes_nothing(tmp_path: Path, papers: Path) -> None:
    root = tmp_path / "projects"
    with pytest.raises(EvalError, match="above --max-usd"):
        run_screen(root, KEY, papers, _runtime, model="gpt-4.1-mini", max_usd=0.0001)
    assert not root.exists()


def test_a_run_refuses_a_taken_slug_and_a_bad_pdf(tmp_path: Path, papers: Path) -> None:
    root = tmp_path / "projects"
    (root / "taken").mkdir(parents=True)
    with pytest.raises(EvalError, match="taken exists"):
        run_screen(root, KEY, papers, _runtime, slug="taken")
    (papers / "beta.pdf").write_bytes(b"%PDF-1.4 changed")
    with pytest.raises(EvalError, match="paper beta"):
        run_screen(root, KEY, papers, _runtime, slug="fresh")
    assert sorted(p.name for p in root.iterdir()) == ["taken"]


def test_the_command_writes_the_result(
    tmp_path: Path, papers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.cli import main

    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: _runtime(tracker))
    out = tmp_path / "result.json"
    args = ["screen", "--key", str(KEY), "--papers", str(papers), "--slug", "h2h-cli"]
    args += ["--runtime", "fake", "--model", "fake-1", "--max-usd", "1", "--out", str(out)]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-headtohead", *args]) == 0
    result = HeadToHeadResult.model_validate_json(out.read_text())
    assert result.slug == "h2h-cli" and result.max_usd == 1.0
    _expected_ft_and_combined(result)
    with pytest.raises(SystemExit):
        main(["eval-headtohead", "screen", "--papers", str(papers)])  # --key is required


def test_each_estimate_row_carries_its_real_spend(tmp_path: Path, papers: Path) -> None:
    """#924 review: each row's spend is that step's, and together they make the run's total."""
    result = run_screen(tmp_path / "p", KEY, papers, _runtime, model="gpt-4.1-mini", max_usd=5)
    rows = {e.run: e for e in result.cost_estimate}
    assert all(e.spent_usd > 0 for e in rows.values())
    assert abs(sum(e.spent_usd for e in rows.values()) - result.total_cost_usd) < 1e-6
    assert all(e.inside == (e.low_usd <= e.spent_usd <= e.high_usd) for e in rows.values())


def test_a_run_whose_scoping_always_fails_says_so_and_scores_nothing(
    tmp_path: Path, papers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#924 review: the step fails every attempt; the run stops there, says why, and no stage is
    scored (undecided counts as kept, so scoring it would show recall 1.0); the command writes
    the result and exits 1."""
    from literate.cli import main

    def broken(tracker: Any) -> FakeRuntime:
        return FakeRuntime(lambda messages: FakeTurn.failure("the model is down"), tracker)

    result = run_screen(tmp_path / "p", KEY, papers, broken, slug="down", model="fake-1")
    assert result.stopped is not None and result.stopped.startswith("scoping: EvalError")
    assert "failed 3 times" in result.stopped and result.reached == "scoping"
    assert result.screening.model_dump() == {
        "title_abstract": None, "full_text": None, "combined": None,
    }  # fmt: skip
    assert result.title_abstract == ()
    assert [e.run for e in result.cost_estimate] == ["scoping"]  # the steps that never ran
    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: broken(tracker))
    out = tmp_path / "down.json"
    args = ["screen", "--key", str(KEY), "--papers", str(papers), "--slug", "down-cli"]
    args += ["--runtime", "fake", "--model", "fake-1", "--out", str(out)]
    assert main(["--projects-dir", str(tmp_path / "p"), "eval-headtohead", *args]) == 1
    assert HeadToHeadResult.model_validate_json(out.read_text()).stopped is not None


def _budget_for_two_full_texts(
    tmp_path: Path, papers: Path, monkeypatch: pytest.MonkeyPatch
) -> float:
    """A budget under which exactly two of the four full-text papers are decided, derived from an
    unlimited run's own calls, so a longer prompt does not move the stop (#938): the third
    full-text call is refused (its spend before plus its estimate cross it), the second is not."""
    from literate.runtime.cost import CostTracker

    seen: list[tuple[float, float]] = []  # (spent before the call, its estimate), in order
    check = CostTracker.check

    def spy(self: CostTracker, *args: Any, **kwargs: Any) -> float:
        estimate = check(self, *args, **kwargs)
        seen.append((self.spent_usd, estimate))
        return estimate

    with monkeypatch.context() as m:
        m.setattr(CostTracker, "check", spy)
        m.setenv("LITERATE_BUDGET_USD", "100")
        probe = run_screen(tmp_path / "probe", KEY, papers, _runtime, model="gpt-4.1-mini")
    assert probe.stopped is None
    second, third = seen[-3], seen[-2]  # the four full-text calls are the run's last
    allowed, refused = sum(second), sum(third)
    assert allowed < refused
    budget = (allowed + refused) / 2
    assert all(sum(c) < budget for c in seen[:-2])  # every earlier call still fits
    return budget


def test_a_run_stopped_by_the_budget_scores_what_was_decided(
    tmp_path: Path, papers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#924 review: the budget runs out part-way through full-text screening (each call is
    refused when its estimate would take spending past it): the run stops there, says so, and
    scores what was decided, the undecided papers counted and shown. The budget is derived from
    the calls themselves (#938), so exactly two full-text papers are decided."""
    budget = _budget_for_two_full_texts(tmp_path, papers, monkeypatch)
    monkeypatch.setenv("LITERATE_BUDGET_USD", f"{budget:.10f}")
    result = run_screen(tmp_path / "p", KEY, papers, _runtime, slug="poor", model="gpt-4.1-mini")
    assert result.stopped is not None and result.stopped.startswith("fulltext:")
    assert "budget" in result.stopped
    ta = result.screening.title_abstract
    assert ta is not None and ta.undecided == 0 and (ta.tp, ta.fn, ta.fp, ta.tn) == (2, 0, 1, 1)
    ft = result.screening.full_text
    assert ft is not None and (ft.papers, ft.undecided) == (4, 2)
    assert all(r.agent == FT[r.key] for r in result.full_text if r.agent)  # as the agent decided
    assert [e.run for e in result.cost_estimate] == ["scoping", "filter", "filter.fulltext"]


def _big_key(tmp_path: Path, n: int) -> tuple[Path, Path]:
    """A key of ``n`` papers (the first half included) and its PDFs."""
    import hashlib

    key, pdfs = tmp_path / "bigkey", tmp_path / "bigpdfs"
    pdfs.mkdir()
    shutil.copytree(KEY, key)
    listed = yaml.safe_load((key / "papers.yaml").read_text())
    rows = []
    for i in range(n):
        name = f"p{i:02d}"
        data = make_pdf([[f"Paper {name}", f"Study text of {name}."]])
        (pdfs / f"{name}.pdf").write_bytes(data)
        decision = "include" if i < n // 2 else "exclude"
        rows.append({"key": name, "title": f"Paper {name}", "doi": None, "file": f"{name}.pdf",
                     "sha256": hashlib.sha256(data).hexdigest(), "decision": decision,
                     "reason": None})  # fmt: skip
    listed["papers"] = rows
    (key / "papers.yaml").write_text(yaml.safe_dump(listed))
    return key, pdfs


@pytest.mark.blind_check
def test_the_blind_check_is_accepted_and_every_paper_screened(tmp_path: Path) -> None:
    """#924 review: the stand-in labels every paper include, so the blind check on the papers
    after the calibration sample cannot pass; the driver accepts it with a reason and screens
    on. More papers than the calibration sample (20) and the check (10) together."""
    key, pdfs = _big_key(tmp_path, 34)

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        if "Criteria:\n" not in first:
            return FakeTurn.final({**SCOPING_OUTPUT, "outcomes": [{"name": "Recall"}]})
        name = next(f"p{i:02d}" for i in range(34) if f"Study text of p{i:02d}." in first)
        met = "met" if int(name[1:]) < 17 else "not_met"
        checks = [{"id": "I1", "verdict": met, "reason": "r"}]
        checks.append({"id": "E1", "verdict": "not_met", "reason": "r"})
        out = {"checks": checks, "reason": "r", "confidence": 0.9}
        return FakeTurn.final({**out, "other_reason": None} if "Full text:" in first else out)

    runtime = lambda t: FakeRuntime(script, t)  # noqa: E731
    result = run_screen(tmp_path / "p", key, pdfs, runtime, model="fake-1", max_usd=1000)
    assert result.blind_check_overridden is True and result.stopped is None, result.stopped
    assert all(r.agent is not None for r in result.title_abstract)
    ta = result.screening.title_abstract
    assert ta is not None and (ta.tp, ta.fn, ta.fp, ta.tn) == (17, 0, 0, 17)


def _result(kappas: dict[str, float | None]) -> HeadToHeadResult:
    """A result whose stages have only the given kappas (``None`` for a stage not reached)."""
    base = screen_scores(_rows(TA))
    assert base is not None
    stages = {
        stage: None if kappa is None else base.model_copy(update={"kappa": kappa})
        for stage, kappa in kappas.items()
    }
    return HeadToHeadResult.model_construct(screening=Screening(**stages), total_cost_usd=0.1)


def test_the_spread_matches_a_hand_computed_case() -> None:
    """#925: kappas 0.5, 0.7 and 0.6 at title/abstract give mean 0.6, range 0.5 to 0.7; full
    text reached by two runs only (0.2, 0.4) gives n 2, mean 0.3; a run that stopped before full
    text is not counted there."""
    results = [
        _result({"title_abstract": 0.5, "full_text": 0.2, "combined": None}),
        _result({"title_abstract": 0.7, "full_text": None, "combined": None}),
        _result({"title_abstract": 0.6, "full_text": 0.4, "combined": None}),
    ]
    got = spread(results)
    assert got["title_abstract"]["kappa"].model_dump() == {
        "n": 3, "mean": 0.6, "min": 0.5, "max": 0.7,
    }  # fmt: skip
    assert got["full_text"]["kappa"].model_dump() == {"n": 2, "mean": 0.3, "min": 0.2, "max": 0.4}
    assert got["title_abstract"]["recall"].model_dump() == {
        "n": 3, "mean": 1.0, "min": 1.0, "max": 1.0,
    }  # fmt: skip
    assert "combined" not in got
    part = _result({"title_abstract": 0.9, "full_text": None, "combined": None})
    part = part.model_copy(update={"stopped": "title_abstract: budget"})
    stage = part.screening.title_abstract
    assert stage is not None
    part = part.model_copy(update={"screening": Screening(
        title_abstract=stage.model_copy(update={"undecided": 1}), full_text=None, combined=None
    )})  # fmt: skip
    assert spread([*results, part])["title_abstract"]["kappa"].n == 3  # left out


def test_repeated_runs_on_the_fake_runtime(tmp_path: Path, papers: Path) -> None:
    """#925 review: three runs whose decisions differ (the agent's title/abstract verdict on
    delta is exclude, include, then unsure): each run is scored on its own and the spread is
    theirs, not one run's repeated."""
    calls = {"n": 0}

    def varying(tracker: Any) -> FakeRuntime:
        calls["n"] += 1  # each run builds a runtime twice: for its estimate, then to run
        run = (calls["n"] - 1) // 2
        delta = ["exclude", "include", "unsure"][run]

        def script(messages: list[Any]) -> FakeTurn:
            first = messages[0].content
            if (
                "Criteria:\n" in first
                and "Full text:" not in first
                and "Study text of delta." in first
            ):
                met, ex = VERDICTS[delta]
                checks = [{"id": "I1", "verdict": met, "reason": "r"}]
                checks.append({"id": "E1", "verdict": ex, "reason": "r"})
                return FakeTurn.final({"checks": checks, "reason": "r", "confidence": 0.9})
            return _script(messages)

        return FakeRuntime(script, tracker)

    root = tmp_path / "projects"
    result = run_repeated(root, KEY, papers, varying, repeats=3, slug="rep", model="fake-1")
    assert [r.slug for r in result.runs] == ["rep-r1", "rep-r2", "rep-r3"]
    assert all((root / r.slug).is_dir() for r in result.runs) and result.stopped is None
    kappas = [r.screening.title_abstract.kappa for r in result.runs]  # type: ignore[union-attr]
    assert kappas[0] != kappas[1]  # the runs did differ
    got = result.spread["title_abstract"]["kappa"]
    assert got.n == 3 and (got.min, got.max) == (min(kappas), max(kappas))  # type: ignore[type-var]
    assert got.mean == round(sum(kappas) / 3, 3)  # type: ignore[arg-type]
    assert result.max_usd == 2.0


def test_a_later_run_the_cap_no_longer_covers_keeps_the_runs_made(
    tmp_path: Path, papers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#925 review: run 1 costs more than its estimate, so what is left of the cap does not cover
    the two runs left: run 1 is kept with its spread, the reason is recorded, no -r2 project is
    made, and the command writes the file and exits 1."""
    from literate.cli import main

    def dear(tracker: Any) -> FakeRuntime:  # every call 100 times the default tokens
        return FakeRuntime(
            lambda m: _script(m).model_copy(update={"tokens_in": 10_000, "tokens_out": 5_000}),
            tracker,
        )

    probe = run_screen(tmp_path / "probe", KEY, papers, dear, model="gpt-4.1-mini", max_usd=100)
    high, spend = probe.estimate_high_usd, probe.total_cost_usd
    assert spend > high * 1.2  # one run costs more than its estimate
    # three runs fit the estimate; after run 1, what is left covers one more run but not the
    # two left, so run 2 is refused (it would start if it checked only itself)
    cap = 2 * high + spend - 0.1 * high
    root = tmp_path / "projects"
    result = run_repeated(root, KEY, papers, dear, repeats=3, slug="dear", model="gpt-4.1-mini",
                          max_usd=cap)  # fmt: skip
    assert [r.slug for r in result.runs] == ["dear-r1"] and not (root / "dear-r2").exists()
    assert result.stopped is not None and result.stopped.startswith("run 2 of 3 refused:")
    assert result.spread["title_abstract"]["kappa"].n == 1 and result.max_usd == cap
    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: dear(tracker))
    out = tmp_path / "dear.json"
    args = ["screen", "--key", str(KEY), "--papers", str(papers), "--slug", "dear-cli"]
    args += ["--runtime", "fake", "--model", "gpt-4.1-mini", "--max-usd", f"{cap:.6f}"]
    args += ["--out", str(out), "--repeats", "3"]
    assert main(["--projects-dir", str(tmp_path / "cli"), "eval-headtohead", *args]) == 1
    written = RepeatedResult.model_validate_json(out.read_text())
    assert len(written.runs) == 1 and written.stopped is not None


def test_the_cap_covers_every_repeated_run(tmp_path: Path, papers: Path) -> None:
    """#925: the estimate is checked as N runs: a cap one run fits under refuses three."""
    root = tmp_path / "projects"
    one = run_screen(root, KEY, papers, _runtime, slug="one", model="gpt-4.1-mini", max_usd=5)
    cap = one.estimate_high_usd * 2  # room for two runs, not three
    with pytest.raises(EvalError, match="the estimate of 3 runs"):
        run_repeated(root, KEY, papers, _runtime, repeats=3, slug="three", model="gpt-4.1-mini",
                     max_usd=cap)  # fmt: skip
    assert not any(p.name.startswith("three") for p in root.iterdir())
    with pytest.raises(EvalError, match="must be 1 or more"):
        run_repeated(root, KEY, papers, _runtime, repeats=0)


def test_the_command_reports_the_spread(
    tmp_path: Path, papers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.cli import main

    monkeypatch.setattr("literate.cli.make_runtime", lambda name, tracker, **kw: _runtime(tracker))
    out = tmp_path / "result.json"
    args = ["screen", "--key", str(KEY), "--papers", str(papers), "--slug", "h2h-rep"]
    args += ["--runtime", "fake", "--model", "fake-1", "--max-usd", "1", "--out", str(out)]
    assert (
        main(["--projects-dir", str(tmp_path / "p"), "eval-headtohead", *args, "--repeats", "2"])
        == 0
    )
    result = RepeatedResult.model_validate_json(out.read_text())
    assert result.repeats == 2 and len(result.runs) == 2
    assert result.spread["title_abstract"]["kappa"].mean == 0.5


COMMITTED = Path(__file__).resolve().parents[1] / "eval" / "headtohead"


@pytest.mark.parametrize("review", ["croak2025", "mohamed2026", "mu2026"])
def test_a_committed_answer_key_is_valid(review: str) -> None:
    """Each committed answer key reads as the eval reads it (its PDFs are not in the repository):
    a known licence, a protocol the app accepts, unique keys, bare file names, and a reason on
    every exclusion."""
    from literate.evaluation import load_protocol

    listed = PapersFile.model_validate(
        yaml.safe_load((COMMITTED / review / "papers.yaml").read_text())
    )
    assert listed.licence.startswith("CC BY") and listed.source
    load_protocol(COMMITTED / review / "protocol.yaml")
    keys = [p.key for p in listed.papers]
    assert len(keys) == len(set(keys)) and keys
    assert all(Path(p.file).name == p.file and p.file.endswith(".pdf") for p in listed.papers)
    assert all(p.reason for p in listed.papers if p.decision == "exclude")
    assert all(len(p.sha256) == 64 for p in listed.papers)
    sums = [p.sha256 for p in listed.papers]
    assert len(sums) == len(set(sums))  # one paper listed twice cannot be run (#941 review)
