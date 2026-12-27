"""The head-to-head eval on a published review's answer key (SPEC §6, #716 part 1, #924).

An answer key is a folder ``eval/headtohead/<review>/``:

- ``protocol.yaml``: the review's protocol, as the app's protocol YAML (:func:`load_protocol`);
- ``papers.yaml``: ``source`` (the review's citation), ``licence`` (the licence its gold table is
  redistributed under), and ``papers``, each with ``key``, ``title``, ``doi``, ``sha256``,
  ``file`` (the PDF's name), ``decision`` (``include`` or ``exclude``) and ``reason``.

PDFs are never committed: :func:`load_key` checks each one in a papers folder by checksum.

The scores (:func:`screen_scores`) compare an agent's screening decisions with the review's, per
stage and combined, with ``unsure`` and undecided counting as kept, since a person sees them next.

:func:`run_screen` (the ``screen`` mode) makes a systematic project on the review's included and
excluded papers and drives :class:`ProjectFlow` directly: the review's fixed protocol is adopted
after scoping, the PDFs are uploaded, and the stand-in person supplies only what the app demands
before it runs: title/abstract labels, which are ``include`` for every paper since every paper
here reached the published review's full-text stage. The agents' own decisions are what is
scored.

The run is estimated first, on a throwaway copy: it is refused with nothing written when the high
end is above ``max_usd``.
"""

from __future__ import annotations

import hashlib
import math
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.core import miss_rate
from literate.core.calibration import cohen_kappa
from literate.core.cost_estimate import HIGH_FACTOR, LOW_FACTOR, RUNS, estimate_run
from literate.core.decisions import FILTER, FULLTEXT, latest_agent_decisions
from literate.core.dual import adjudicate, is_dual, phase_report
from literate.core.flow import ProjectFlow
from literate.core.holdout import accept_check
from literate.core.machine import auto_approve_enabled
from literate.core.models import DecisionValue, PaperRecord
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import protocol_from_yaml
from literate.eval_features import DEFAULT_MODEL, EstimateCheck, inside
from literate.evaluation import (
    AUTO,
    STAND_IN,
    EvalError,
    RuntimeFactory,
    _agent_only,
    load_protocol,
    paper_id_for,
    skip_step,
)
from literate.ingest.upload import read_uploads, upload_data
from literate.runtime.base import AgentRuntime
from literate.runtime.cost import CostTracker, budget_from_env
from literate.stages.filter import run_filter
from literate.stages.fulltext import run_fulltext
from literate.stages.scoping import run_scoping

DEFAULT_MAX_USD = 2.00
KEPT = frozenset({"include", "unsure", None})
"""An agent decision that keeps a paper; ``None`` (undecided) goes on to a person too."""
TA_REASON = "reached the published review's full-text stage"
ATTEMPTS = 3
"""How many times a failed scoping, filter or full-text run is tried."""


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


class Screening(BaseModel):
    """The screening scores of one run, per stage and combined."""

    model_config = ConfigDict(frozen=True)

    title_abstract: ScreenScores | None = None
    full_text: ScreenScores | None = None
    combined: ScreenScores | None = None


class HeadToHeadResult(BaseModel):
    """What one ``eval-headtohead screen`` run measured; ``eval/results/<date>-<slug>.json``."""

    model_config = ConfigDict(frozen=True)

    mode: Literal["screen"] = "screen"
    slug: str
    review: str
    source: str
    licence: str
    model: str
    runtime: str
    papers: int
    included: int
    excluded: int
    max_usd: float
    estimate_low_usd: float
    estimate_high_usd: float
    cost_estimate: tuple[EstimateCheck, ...]
    reached: str
    stopped: str | None = None
    blind_check_overridden: bool = False
    adjudicated: int = 0
    screening: Screening
    title_abstract: tuple[Judged, ...] = ()
    full_text: tuple[Judged, ...] = ()
    total_cost_usd: float = 0.0
    wall_seconds: float = 0.0


def _check(run: str, items: int, source: str, low: float, high: float) -> EstimateCheck:
    """An estimate row before the run; :func:`run_screen` fills its real spend afterwards."""
    return EstimateCheck(
        run=run, items=items, source=source, low_usd=low, high_usd=high, spent_usd=0.0, inside=True
    )


def _estimates(
    key: AnswerKey, ids: Sequence[str], runtime_for: RuntimeFactory, model: str
) -> tuple[tuple[EstimateCheck, ...], str]:
    """The estimates of scoping, title/abstract and full-text screening (every paper reaching
    full text, the most there can be), on a throwaway project; and the runtime's name."""
    with tempfile.TemporaryDirectory() as scratch:
        flow = ProjectFlow.create(Path(scratch), "estimate", "Estimate", "systematic")
        for pid, paper in zip(ids, key.papers, strict=True):
            flow.store.write_paper(PaperRecord(id=pid, title=paper.title, source="upload"))
        tracker = CostTracker(flow.store)
        runtime = getattr(runtime_for(tracker), "name", "unknown")
        out = []
        for run in ("scoping", "filter"):
            e = estimate_run(flow.store, run, tracker, runtime=runtime, model=model)
            row = e.estimates[0]
            out.append(_check(run, e.items, e.source, row.low_usd, row.high_usd))
        kind = RUNS[FULLTEXT]
        cost = len(ids) * tracker.cost_of(model, kind.tokens_in, kind.tokens_out)
        low, high = round(cost * LOW_FACTOR, 6), round(cost * HIGH_FACTOR, 6)
        out.append(_check(FULLTEXT, len(ids), "defaults", low, high))
    return tuple(out), runtime


def run_screen(
    root: Path,
    key_dir: Path,
    papers_dir: Path,
    runtime_for: RuntimeFactory,
    *,
    slug: str = "eval-headtohead",
    model: str = DEFAULT_MODEL,
    max_usd: float = DEFAULT_MAX_USD,
    preflight: Callable[[], None] | None = None,
    runs: int = 1,
) -> HeadToHeadResult:
    """Run the ``screen`` mode (see the module doc) in the new systematic project ``slug``.

    A failed step stops the run; the result scores what the agents decided up to there and says
    where it stopped. Retries of failed runs are not in the estimate: ``LITERATE_BUDGET_USD``
    caps the spend.

    Raises:
        EvalError: auto-approval is off, the slug is bad or taken, the key or a PDF is wrong, or
            the estimate's high end is above ``max_usd``; nothing is written.
    """
    if not auto_approve_enabled():
        raise EvalError("the eval approves as 'auto': set LITERATE_AUTO_APPROVE=1")
    try:
        validate_slug(slug)
    except InvalidNameError as exc:
        raise EvalError(f"bad project slug: {exc}") from exc
    if (root / slug).exists():
        raise EvalError(f"project {slug} exists; the eval never overwrites")
    key = load_key(key_dir, papers_dir)
    ids = [paper_id_for(f) for f in key.files]
    if len(set(ids)) != len(ids):
        raise EvalError("two papers of the key are the same PDF")
    if preflight is not None:
        preflight()
    estimates, runtime_name = _estimates(key, ids, runtime_for, model)
    low = round(sum(e.low_usd for e in estimates), 6)
    high = round(sum(e.high_usd for e in estimates), 6)
    if high * runs > max_usd + 1e-9:  # ``runs``: this run is one of that many (#925)
        what = "the estimate" if runs == 1 else f"the estimate of {runs} runs"
        raise EvalError(
            f"{what} is ${low * runs:.2f}-${high * runs:.2f}, above --max-usd ${max_usd:.2f}"
        )
    started = time.perf_counter()
    flow = ProjectFlow.create(root, slug, f"Head to head: {key.name}", "systematic")
    tracker = CostTracker(flow.store, budget_usd=budget_from_env())
    driver = _Driver(flow, tracker, runtime_for(tracker), key, ids, model)
    stopped = None
    spent: dict[str, float] = {}  # each estimate row's real spend (#924 review)
    rows = {"scoping": "scoping", "title_abstract": "filter", "fulltext": FULLTEXT}
    for step in (driver.scoping, driver.gather, driver.title_abstract, driver.fulltext):
        before = tracker.spent_usd
        try:
            step()
        except Exception as exc:  # recorded as the reason the run stopped
            stopped = f"{step.__name__}: {type(exc).__name__}: {exc}"
        finally:
            row = rows.get(step.__name__)
            if row is not None:
                spent[row] = round(tracker.spent_usd - before, 6)
        if stopped is not None:
            break
    # rows of steps that never started are left out: they measured nothing (#924 review)
    estimates = tuple(
        e.model_copy(update={"spent_usd": s, "inside": inside(s, e.low_usd, e.high_usd)})
        for e in estimates
        if (s := spent.get(e.run)) is not None
    )
    ta, ft = driver.judged(FILTER), driver.judged(FULLTEXT)
    # a stage is scored only once its agent decided something: undecided counts as kept, so a
    # run that stopped before screening would otherwise show recall 1.0 (#924 review)
    reached_ta = any(r.agent for r in ta)
    reached_ft = flow.machine.current_checkpoint == FULLTEXT and any(r.agent for r in ft)
    return HeadToHeadResult(
        slug=slug,
        review=key.name,
        source=key.source,
        licence=key.licence,
        model=model,
        runtime=runtime_name,
        papers=len(key.papers),
        included=sum(p.decision == "include" for p in key.papers),
        excluded=sum(p.decision == "exclude" for p in key.papers),
        max_usd=max_usd,
        estimate_low_usd=low,
        estimate_high_usd=high,
        cost_estimate=estimates,
        reached=flow.machine.current_checkpoint,
        stopped=stopped,
        blind_check_overridden=driver.overridden,
        adjudicated=driver.adjudicated,
        screening=Screening(
            title_abstract=screen_scores(ta) if reached_ta else None,
            full_text=screen_scores(ft) if reached_ft else None,
            combined=screen_scores(combined(ta, ft)) if reached_ft else None,
        ),
        title_abstract=tuple(ta) if reached_ta else (),
        full_text=tuple(ft) if reached_ft else (),
        total_cost_usd=round(tracker.spent_usd, 6),
        wall_seconds=round(time.perf_counter() - started, 3),
    )


class _Driver:
    """The steps of the ``screen`` mode on one project (ported from the working h2h script)."""

    def __init__(
        self,
        flow: ProjectFlow,
        tracker: CostTracker,
        runtime: AgentRuntime,
        key: AnswerKey,
        ids: Sequence[str],
        model: str,
    ) -> None:
        self.flow, self.tracker, self.runtime, self.model = flow, tracker, runtime, model
        self.key, self.by_id = key, dict(zip(ids, key.papers, strict=True))
        self.overridden, self.adjudicated = False, 0

    def scoping(self) -> None:
        """Scoping on the fixed question, then the review's protocol adopted as written."""
        flow = self.flow
        flow.approve("project", by=AUTO)
        question = " ".join(protocol_from_yaml(self.key.protocol).review_question.split())
        request = f"The review question is fixed for this evaluation: {question}"
        reasons = []
        for _ in range(ATTEMPTS):
            o = run_scoping(flow, self.runtime, self.tracker, request=request, model=self.model)
            if o.ok:
                break
            reasons.append(o.reason or "")
        else:
            raise EvalError(f"scoping failed {ATTEMPTS} times: {reasons[-1]}")
        flow.edit_protocol(self.key.protocol, by=STAND_IN)
        flow.approve("scoping", by=AUTO)

    def gather(self) -> None:
        """The PDFs uploaded; search and snowball skipped (upload is the source)."""
        flow = self.flow
        upload_data(flow, read_uploads(flow, list(self.key.files)), STAND_IN)
        flow.approve("gather.upload", by=AUTO)
        skip_step(flow, "gather.search")
        skip_step(flow, "gather.snowball")

    def title_abstract(self) -> None:
        """The stand-in labels every paper ``include``; the filter agent screens; the stand-in
        settles each disagreement with ``include``; the stage is approved."""
        flow = self.flow
        flow.decide([(p, "include", "manual", TA_REASON) for p in self.by_id], by=STAND_IN)
        stop = None
        for _ in range(ATTEMPTS):
            o = run_filter(flow, self.runtime, self.tracker, model=self.model)
            if o.ok:
                break
            stop = f"{o.stop_reason}: {o.reason or ''}"
            if o.stop_reason == "below_threshold":  # the stand-in's labels are not a calibration
                reason = "evaluation run: the agent's own decisions are what is measured"
                accept_check(flow.store, reason, STAND_IN)
                self.overridden = True
            elif o.stop_reason == "budget":
                break
        else:
            raise EvalError(f"the filter did not complete: {stop}")
        if not o.ok:
            raise EvalError(f"the filter did not complete: {stop}")
        due = _agent_only(flow)
        if due:
            flow.confirm(due, by=STAND_IN)
        if is_dual(flow.store):
            for d in phase_report(flow.store, FILTER).disagreements:
                if not d.settled:
                    adjudicate(
                        flow.store, FILTER, d.paper_id, "include", "manual", TA_REASON, STAND_IN
                    )
                    self.adjudicated += 1
        flow.approve(FILTER, by=AUTO)

    def fulltext(self) -> None:
        """The full-text agent screens every report."""
        o = None
        for _ in range(ATTEMPTS):
            o = run_fulltext(self.flow, self.runtime, self.tracker, model=self.model)
            if o.ok or o.stop_reason == "budget":
                break
        if o is None or not o.ok:
            why = "no run" if o is None else f"{o.stop_reason}: {o.reason or ''}"
            raise EvalError(f"full-text screening did not complete: {why}")

    def judged(self, stage: str) -> list[Judged]:
        """Every paper's gold decision and the agent's current one at ``stage``."""
        agent = latest_agent_decisions(self.flow.store, stage)
        return [
            Judged(
                key=p.key,
                gold=p.decision,
                gold_reason=p.reason,
                agent=agent[pid].decision if pid in agent else None,
            )
            for pid, p in self.by_id.items()
        ]


MEASURES = ("recall", "specificity", "precision", "kappa", "pabak", "mcc")
"""The screening measures whose spread over repeated runs is reported (#925)."""


class Spread(BaseModel):
    """One measure over repeated runs: the mean and range of the runs that measured it."""

    model_config = ConfigDict(frozen=True)

    n: int
    mean: float
    min: float
    max: float


class RepeatedResult(BaseModel):
    """``eval-headtohead screen --repeats N``: every run's result, and each measure's spread per
    stage (``title_abstract``, ``full_text``, ``combined``) over the runs that reached it."""

    model_config = ConfigDict(frozen=True)

    repeats: int
    max_usd: float
    """The cap the person set for all the runs (each run's own ``max_usd`` is what was left)."""
    runs: tuple[HeadToHeadResult, ...]
    spread: dict[str, dict[str, Spread]]
    stopped: str | None = None
    """Why fewer than ``repeats`` runs were made: a later run the rest of the cap did not cover."""
    total_cost_usd: float


def spread(results: Sequence[HeadToHeadResult]) -> dict[str, dict[str, Spread]]:
    """Each stage's :data:`MEASURES` over ``results``: a run that did not score a stage, or
    left a measure undefined (``None``), is not counted for it; a measure no run gave is left
    out. A stage a stopped run left part-screened (undecided papers) is not counted."""
    out: dict[str, dict[str, Spread]] = {}
    for stage in ("title_abstract", "full_text", "combined"):
        scored = [
            s
            for r in results
            if (s := getattr(r.screening, stage)) is not None
            # a stage a stopped run left part-screened counts its undecided papers as kept,
            # which would skew the spread: it is left out (#925 review)
            and not (r.stopped is not None and s.undecided > 0)
        ]
        for measure in MEASURES:
            values = [v for s in scored if (v := getattr(s, measure)) is not None]
            if values:
                out.setdefault(stage, {})[measure] = Spread(
                    n=len(values),
                    mean=round(sum(values) / len(values), 3),
                    min=min(values),
                    max=max(values),
                )
    return out


def run_repeated(
    root: Path,
    key_dir: Path,
    papers_dir: Path,
    runtime_for: RuntimeFactory,
    *,
    repeats: int,
    slug: str = "eval-headtohead",
    model: str = DEFAULT_MODEL,
    max_usd: float = DEFAULT_MAX_USD,
    preflight: Callable[[], None] | None = None,
) -> RepeatedResult:
    """``repeats`` runs of :func:`run_screen`, in the projects ``<slug>-r1`` … ``<slug>-rN``,
    and the spread of every measure (#925): single runs on the same papers differed by kappa 0.13.

    ``max_usd`` covers all the runs: the first refuses, with nothing written, when ``repeats``
    times its estimate is above it, and each later run checks the runs left against what is left
    of ``max_usd`` after the spend so far. When a later run is refused (the runs so far cost more
    than estimated), the loop stops there: the runs already made are kept, with their spread, and
    ``stopped`` says why.

    Raises:
        EvalError: ``repeats`` is below 1, one of the slugs is taken, or the first run refused.
    """
    if repeats < 1:
        raise EvalError(f"--repeats is {repeats}; it must be 1 or more")
    slugs = [f"{slug}-r{i}" for i in range(1, repeats + 1)]
    taken = [s for s in slugs if (root / s).exists()]
    if taken:
        raise EvalError(f"project {taken[0]} exists; the eval never overwrites")
    results: list[HeadToHeadResult] = []
    stopped = None
    for i, name in enumerate(slugs):
        left = max_usd - sum(r.total_cost_usd for r in results)
        try:
            result = run_screen(
                root,
                key_dir,
                papers_dir,
                runtime_for,
                slug=name,
                model=model,
                max_usd=left,
                preflight=preflight if i == 0 else None,
                runs=repeats - i,
            )
        except EvalError as exc:
            if i == 0:
                raise  # nothing was run or written
            stopped = f"run {i + 1} of {repeats} refused: {exc}"
            break
        results.append(result)
    return RepeatedResult(
        repeats=repeats,
        max_usd=max_usd,
        runs=tuple(results),
        spread=spread(results),
        stopped=stopped,
        total_cost_usd=round(sum(r.total_cost_usd for r in results), 6),
    )
