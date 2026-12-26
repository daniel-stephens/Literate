"""The head-to-head eval's answer keys and screening scores on a fixture key (#924). No network,
no LLM."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from literate.eval_headtohead import (
    Judged,
    combined,
    load_key,
    screen_scores,
    wilson,
)
from literate.evaluation import EvalError
from tests.ingest.pdfgen import make_pdf

KEY = Path(__file__).parent / "fixtures" / "headtohead" / "tiny"
GOLD = {"alpha": "include", "beta": "include", "gamma": "exclude", "delta": "exclude"}
# an agent's decisions on each paper, at title/abstract and at full text
TA = {"alpha": "include", "beta": "include", "gamma": "unsure", "delta": "exclude"}
FT = {"alpha": "include", "beta": "exclude", "gamma": "exclude", "delta": "include"}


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
