"""The head-to-head eval on a published review's answer key (SPEC §6, #716 part 1, #924).

An answer key is a folder ``eval/headtohead/<review>/``:

- ``protocol.yaml``: the review's protocol, as the app's protocol YAML (:func:`load_protocol`);
- ``papers.yaml``: ``source`` (the review's citation), ``licence`` (the licence its gold table is
  redistributed under), and ``papers``, each with ``key``, ``title``, ``doi``, ``sha256``,
  ``file`` (the PDF's name), ``decision`` (``include`` or ``exclude``) and ``reason``.

PDFs are never committed: :func:`load_key` checks each one in a papers folder by checksum.

The scores (:func:`screen_scores`) compare an agent's screening decisions with the review's, per
stage and combined, with ``unsure`` and undecided counting as kept, since a person sees them next.
The ``screen`` driver and its command that produce those decisions follow in the next part (#924).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.core import miss_rate
from literate.core.calibration import cohen_kappa
from literate.core.models import DecisionValue
from literate.evaluation import (
    EvalError,
    load_protocol,
)

KEPT = frozenset({"include", "unsure", None})
"""An agent decision that keeps a paper; ``None`` (undecided) goes on to a person too."""


class KeyPaper(BaseModel):
    """One paper of an answer key and the published review's decision on it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    title: str
    doi: str | None = None
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    file: str
    decision: Literal["include", "exclude"]
    reason: str | None = None


class PapersFile(BaseModel):
    """``papers.yaml``: where the gold table comes from, and its papers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    licence: str
    papers: tuple[KeyPaper, ...] = Field(min_length=1)


class AnswerKey(BaseModel):
    """A loaded answer key whose PDFs passed their checksums."""

    model_config = ConfigDict(frozen=True)

    name: str
    source: str
    licence: str
    protocol: str
    """The review's protocol as canonical YAML."""
    papers: tuple[KeyPaper, ...]
    files: tuple[Path, ...]
    """Each paper's PDF, in the order of ``papers``."""


def sha256_of(path: Path) -> str:
    """The hex SHA-256 of the file at ``path``."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_key(key_dir: Path, papers_dir: Path) -> AnswerKey:
    """The answer key in ``key_dir``, with each paper's PDF found in ``papers_dir``.

    Raises:
        EvalError: a file of the key cannot be read or is not valid, a key is repeated, or a
            paper's PDF is missing or its checksum differs (the error names the paper).
    """
    path = key_dir / "papers.yaml"
    try:
        listed = PapersFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise EvalError(f"cannot read the answer key {path}: {exc}") from exc
    protocol, _ = load_protocol(key_dir / "protocol.yaml")
    keys = [p.key for p in listed.papers]
    repeated = sorted({k for k in keys if keys.count(k) > 1})
    if repeated:
        raise EvalError(f"{path}: the paper keys {', '.join(repeated)} are repeated")
    files = []
    for paper in listed.papers:
        if Path(paper.file).name != paper.file:  # a name in the folder, never a path out of it
            raise EvalError(f"paper {paper.key}: {paper.file!r} is not a bare file name")
        pdf = papers_dir / paper.file
        if not pdf.is_file():
            raise EvalError(f"paper {paper.key}: {pdf} is missing")
        if sha256_of(pdf) != paper.sha256:
            raise EvalError(f"paper {paper.key}: the checksum of {pdf} differs from the key's")
        files.append(pdf)
    return AnswerKey(
        name=key_dir.name,
        source=listed.source,
        licence=listed.licence,
        protocol=protocol,
        papers=listed.papers,
        files=tuple(files),
    )


class Judged(BaseModel):
    """One paper's gold decision and the agent's (``None``: the agent did not decide it)."""

    model_config = ConfigDict(frozen=True)

    key: str
    gold: Literal["include", "exclude"]
    gold_reason: str | None = None
    agent: DecisionValue | None = None


class ScreenScores(BaseModel):
    """Screening scored against the review; ``None`` where there is nothing to divide by."""

    model_config = ConfigDict(frozen=True)

    papers: int
    tp: int
    fn: int
    fp: int
    tn: int
    unsure: int
    undecided: int
    recall: float | None
    recall_ci95: tuple[float, float] | None
    specificity: float | None
    specificity_ci95: tuple[float, float] | None
    precision: float | None
    kappa: float | None
    pabak: float
    mcc: float | None
    missed: tuple[str, ...]
    """Keys of the included papers the agent dropped."""
    false_includes: tuple[str, ...]
    """Keys of the excluded papers the agent kept."""
    false_includes_by_gold_reason: dict[str, int]


def wilson(k: int, n: int) -> tuple[float, float] | None:
    """The 95% Wilson interval of ``k`` successes in ``n`` (:func:`miss_rate.wilson`), rounded;
    ``None`` for ``n == 0``."""
    if n == 0:
        return None
    low, high = miss_rate.wilson(k, n)
    return round(low, 3), round(high, 3)


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def screen_scores(rows: Sequence[Judged]) -> ScreenScores | None:
    """The screening scores of ``rows``: ``include``, ``unsure`` and undecided count as kept.
    ``None`` without rows."""
    if not rows:
        return None
    kept = [r.agent in KEPT for r in rows]
    gold_in = [r.gold == "include" for r in rows]
    tp = sum(k and g for k, g in zip(kept, gold_in, strict=True))
    fn = sum(not k and g for k, g in zip(kept, gold_in, strict=True))
    fp = sum(k and not g for k, g in zip(kept, gold_in, strict=True))
    tn = sum(not k and not g for k, g in zip(kept, gold_in, strict=True))
    n = len(rows)
    po = (tp + tn) / n
    kappa = cohen_kappa([(str(k), str(g)) for k, g in zip(kept, gold_in, strict=True)])
    mden = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    by_reason: dict[str, int] = {}
    for r, k in zip(rows, kept, strict=True):
        if k and r.gold == "exclude":
            by_reason[r.gold_reason or "?"] = by_reason.get(r.gold_reason or "?", 0) + 1
    return ScreenScores(
        papers=n,
        tp=tp,
        fn=fn,
        fp=fp,
        tn=tn,
        unsure=sum(r.agent == "unsure" for r in rows),
        undecided=sum(r.agent is None for r in rows),
        recall=_ratio(tp, tp + fn),
        recall_ci95=wilson(tp, tp + fn),
        specificity=_ratio(tn, tn + fp),
        specificity_ci95=wilson(tn, tn + fp),
        precision=_ratio(tp, tp + fp),
        kappa=None if kappa is None else round(kappa, 3),
        pabak=round(2 * po - 1, 3),
        mcc=round((tp * tn - fp * fn) / mden, 3) if mden else None,
        missed=tuple(
            r.key for r, k in zip(rows, kept, strict=True) if r.gold == "include" and not k
        ),
        false_includes=tuple(
            r.key for r, k in zip(rows, kept, strict=True) if r.gold == "exclude" and k
        ),
        false_includes_by_gold_reason=by_reason,
    )


def combined(title_abstract: Sequence[Judged], full_text: Sequence[Judged]) -> list[Judged]:
    """The two stages as one, over every paper of ``title_abstract``: a paper dropped there is
    excluded; a kept one takes its full-text decision, or stays undecided (kept, as a person sees
    it next) when it has none. A full-text row for a paper title/abstract never judged is an
    error: the two lists come from one run."""
    later = {r.key: r for r in full_text}
    unknown = sorted(set(later) - {r.key for r in title_abstract})
    if unknown:
        raise ValueError(f"full-text decisions for papers not screened first: {unknown}")
    return [
        r.model_copy(update={"agent": "exclude"})
        if r.agent not in KEPT
        else later.get(r.key, r.model_copy(update={"agent": None}))
        for r in title_abstract
    ]
