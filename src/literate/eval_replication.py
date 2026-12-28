"""The replication eval on published systematic reviews (SPEC §6, §7 H13-13d).

Each review is a SYNERGY dataset (asreview/synergy-dataset v1.0, CC-BY 4.0): every record the
review's search found, labelled by whether the published review included it. Its question and
criteria, written from the paper, are in ``eval/replication/<key>.yaml``; its records are fetched
once (:func:`fetch_review`) into ``eval/replication/<key>.jsonl``, which is git-ignored.

- *finds* (H13-13d1, #663): the query agent drafts a plan from the review's protocol in a project
  with an empty library (so no included study is a seed) and no database (``eval_search._offline``),
  and :func:`~literate.eval_search.offline_recall` gives the share of the included studies whose
  title and abstract its concept blocks match.
- *keeps* (#657): the filter agent screens every included study and a seeded, capped sample of the
  excluded ones (:func:`sample_excluded`) through ``trial_screen``, in a second project whose
  library is those records; ``include`` and ``unsure`` count as kept.
- *combined*: finds x keeps, and the exact share both matched and kept (:func:`shares`).

The H13-5 estimate of every review's runs comes first, on throwaway copies of the projects: the
run is refused, with nothing written, when the high end of the total is above ``max_usd``.

The query agent was taken out with searching (#973): the eval refuses to run
(:data:`~literate.eval_search.QUERY_AGENT_REMOVED`) until #974 deletes it.
"""

from __future__ import annotations

import csv
import io
import json
import random
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.request import urlopen

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from literate.core.cost_estimate import estimate_run
from literate.core.flow import ProjectFlow
from literate.core.machine import auto_approve_enabled
from literate.core.models import PaperRecord
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import ProtocolError, protocol_from_yaml, protocol_to_yaml
from literate.core.queryplan import Concept, plan_from_yaml
from literate.eval_features import DEFAULT_MODEL, EstimateCheck, _screen, inside
from literate.eval_search import (
    QUERY_AGENT_REMOVED,
    _offline,
    offline_recall,
    query_agent_available,
    run_query_agent,
)
from literate.evaluation import AUTO, STAND_IN, EvalError, RuntimeFactory, skip_step
from literate.runtime.cost import CostTracker, budget_from_env

SYNERGY_FILES = (
    "https://dataverse.nl/api/datasets/:persistentId/versions/1.0?persistentId=doi:10.34894/HE6NAQ"
)
SYNERGY_FILE = "https://dataverse.nl/api/access/datafile/{id}"
DEFAULT_SAMPLE = 150
MAX_SAMPLE = 500
"""The most excluded records a review's screening samples, whatever is asked."""
DEFAULT_MAX_USD = 1.00
REVIEWS = ("Radjenovic_2013", "Hall_2012")
"""The reviews the eval runs on by default (``decisions/663.md``)."""
KEPT = frozenset({"include", "unsure"})
"""The filter agent's decisions that keep a paper."""
Opener = Callable[[str], bytes]


class Record(BaseModel):
    """One record of a review's search: its OpenAlex id, and whether the review included it."""

    model_config = ConfigDict(frozen=True)

    id: str
    doi: str | None = None
    title: str
    abstract: str = ""
    year: int | None = None
    included: bool


class Review(BaseModel):
    """``eval/replication/<key>.yaml``: the review, its source, and its protocol."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    citation: str
    source: str
    protocol: dict[str, Any]


def load_review(folder: Path, key: str) -> tuple[Review, str]:
    """The review ``key`` and its protocol as canonical YAML.

    Raises:
        EvalError: the file cannot be read, or its protocol is not valid.
    """
    path = folder / f"{key}.yaml"
    try:
        review = Review.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        protocol = protocol_from_yaml(yaml.safe_dump(review.protocol, sort_keys=False))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError, ProtocolError) as exc:
        raise EvalError(f"cannot read the review {path}: {exc}") from exc
    if review.key != key:
        raise EvalError(f"the review {path} is {review.key!r}, not {key!r}")
    return review, protocol_to_yaml(protocol)


def abstract_text(inverted: Mapping[str, Sequence[int]] | None) -> str:
    """The abstract OpenAlex stores as word to positions."""
    words = sorted((p, w) for w, positions in (inverted or {}).items() for p in positions)
    return " ".join(w for _, w in words)


def parse_synergy(labels_csv: str, works: Iterable[Mapping[str, Any]]) -> list[Record]:
    """The records of one SYNERGY dataset from its ``labels.csv`` and its OpenAlex works, in
    the labels' order; an excluded id with no work (or no title) is left out.

    Raises:
        EvalError: an included study has no work or no title (it would shrink the denominator).
    """
    labels = {
        r["openalex_id"]: r["label_included"] == "1"
        for r in csv.DictReader(io.StringIO(labels_csv))
    }
    by_id = {w["id"]: w for w in works}
    records = []
    for wid, included in labels.items():
        work = by_id.get(wid)
        if work is None or not (work.get("title") or "").strip():
            if included:
                raise EvalError(f"the included study {wid} has no work or title")
            continue
        records.append(
            Record(
                id=wid.rsplit("/", 1)[-1],
                doi=work.get("doi"),
                title=" ".join(work["title"].split()),
                abstract=" ".join(abstract_text(work.get("abstract_inverted_index")).split()),
                year=work.get("publication_year"),
                included=included,
            )
        )
    return records


def read_records(path: Path) -> list[Record]:
    """The records of a ``<key>.jsonl`` file.

    Raises:
        EvalError: the file cannot be read or a line is not a record.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [Record.model_validate_json(line) for line in lines if line.strip()]
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        raise EvalError(f"cannot read the records {path}: {exc}") from exc


def _get(url: str) -> bytes:
    with urlopen(url, timeout=120) as response:
        return bytes(response.read())


def fetch_review(key: str, folder: Path, opener: Opener = _get) -> Path:
    """``folder/<key>.jsonl``, downloaded from SYNERGY v1.0 on Dataverse when it is not there
    yet; offline when it is.

    Raises:
        EvalError: the dataset is not in SYNERGY v1.0, or the download fails.
    """
    target = folder / f"{key}.jsonl"
    if target.is_file():
        return target
    try:
        files = json.loads(opener(SYNERGY_FILES))["data"]["files"]
        mine = {
            f["dataFile"]["filename"]: f["dataFile"]["id"]
            for f in files
            if f.get("directoryLabel") == f"synergy-dataset-v1.0/{key}"
        }
        if "labels.csv" not in mine:
            raise EvalError(f"SYNERGY v1.0 has no dataset {key!r}")
        labels = opener(SYNERGY_FILE.format(id=mine["labels.csv"])).decode("utf-8")
        works: list[dict[str, Any]] = []
        for name in sorted(n for n in mine if n.startswith("works_") and n.endswith(".zip")):
            with zipfile.ZipFile(io.BytesIO(opener(SYNERGY_FILE.format(id=mine[name])))) as z:
                for member in z.namelist():
                    works.extend(json.loads(z.read(member)))
        records = parse_synergy(labels, works)
    except (OSError, HTTPException, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise EvalError(f"cannot fetch {key} from SYNERGY: {exc}") from exc
    if not any(r.included for r in records):
        raise EvalError(f"SYNERGY's {key} has no included study with a work")
    folder.mkdir(parents=True, exist_ok=True)
    # written whole, then moved into place: a cut-off download never looks complete
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=folder, suffix=".part", delete=False
    ) as part:
        part.write("".join(r.model_dump_json() + "\n" for r in records))
    Path(part.name).replace(target)
    return target


def sample_excluded(records: Sequence[Record], n: int, seed: int, key: str) -> list[Record]:
    """``min(n, MAX_SAMPLE)`` excluded records (all when there are fewer), drawn by a
    ``random.Random`` seeded with ``seed`` and ``key``: the same arguments, the same sample,
    whatever the records' order."""
    pool = sorted((r for r in records if not r.included), key=lambda r: r.id)
    size = max(0, min(n, MAX_SAMPLE, len(pool)))
    return random.Random(f"replication:{seed}:{key}").sample(pool, size)


class Shares(BaseModel):
    """The finds, keeps and combined shares of one review (``None``: nothing to divide by)."""

    model_config = ConfigDict(frozen=True)

    finds: float | None
    """The share of the included studies the drafted concepts match."""
    keeps: float | None
    """The share of the included studies the filter agent kept (``include`` or ``unsure``)."""
    excluded_kept: float | None
    """The share of the sampled excluded records the filter agent kept."""
    combined: float | None
    """finds x keeps."""
    found_and_kept: float | None
    """The exact share of the included studies both matched and kept."""


def _matched(
    texts: Sequence[tuple[bool, str]], concepts: Sequence[Concept], *, excluded_only: bool
) -> float | None:
    """The share of the review's records (all, or the excluded ones) the concept blocks match;
    ``None`` without records."""
    rows = {
        str(n): text for n, (included, text) in enumerate(texts) if not (excluded_only and included)
    }
    found = offline_recall(rows, concepts)[0]
    return None if found is None else round(found, 4)


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def shares(
    included: Sequence[str],
    missed: Iterable[str],
    sampled: Sequence[str],
    decided: Mapping[str, str | None] | None,
) -> Shares:
    """The shares of the ``included`` ids, given the ``missed`` ones, the screened excluded ids
    (``sampled``) and the filter agent's ``decided`` (``None``: the screening did not finish).

    A paper whose decision is missing or ``None`` was not judged: it is left out of the
    denominators of ``keeps``, ``excluded_kept`` and ``found_and_kept`` (``decisions/657.md``).
    """
    found = set(included) - set(missed)
    finds = _share(len(found), len(included))
    if decided is None:
        return Shares(
            finds=finds, keeps=None, excluded_kept=None, combined=None, found_and_kept=None
        )
    judged = [p for p in included if decided.get(p) is not None]
    kept = {p for p in judged if decided.get(p) in KEPT}
    keeps = _share(len(kept), len(judged))
    sampled_judged = [p for p in sampled if decided.get(p) is not None]
    return Shares(
        finds=finds,
        keeps=keeps,
        excluded_kept=_share(sum(decided[p] in KEPT for p in sampled_judged), len(sampled_judged)),
        combined=None if finds is None or keeps is None else round(finds * keeps, 4),
        found_and_kept=_share(len(found & kept), len(judged)),
    )


class ReviewResult(BaseModel):
    """What the eval measured on one review."""

    model_config = ConfigDict(frozen=True)

    key: str
    citation: str
    records: int
    included: int
    sampled: int
    """The excluded records screened."""
    shares: Shares
    matched: float | None = None
    """The share of all the review's records the drafted concepts match: how much of what the
    published review's search found a person would still have to screen (#678). The records are
    already on the review's topic, so this overstates how broad the plan is in an open database."""
    matched_excluded: float | None = None
    """The same share among the records the review excluded."""
    concepts: tuple[str, ...]
    queries: tuple[str, ...]
    missed: tuple[str, ...]
    """Titles of the included studies the concepts miss."""
    dropped: tuple[str, ...]
    """Titles of the included studies the filter agent judged and did not keep."""
    unjudged: tuple[str, ...] | None = ()
    """Titles of the screened papers (included and sampled) the filter agent failed to judge;
    they count in no keeps share. Every screened paper when none was judged; ``None`` when the
    budget stopped the screening, since how many were left is then not known."""
    screening_stopped: str | None = None
    """Why the screening stopped (the budget ran out, or no paper was judged); keeps are then
    ``None`` and the finds stand."""
    cost_estimate: tuple[EstimateCheck, ...]
    """The query agent's run, then the screening's."""
    cost_usd: float


class ReplicationResult(BaseModel):
    """What one ``eval-replication`` run measured; ``eval/results/<date>-<slug>.json``."""

    model_config = ConfigDict(frozen=True)

    slug: str
    model: str
    runtime: str
    seed: int
    sample: int
    max_usd: float
    estimate_low_usd: float
    estimate_high_usd: float
    reviews: tuple[ReviewResult, ...] = ()
    total_cost_usd: float = 0.0
    wall_seconds: float = 0.0
    stopped: str | None = None
    note: str | None = None
    """How the file was made, when not by one plain run (a rescore, say)."""


def _start(root: Path, slug: str, protocol: str) -> ProjectFlow:
    """A project with ``protocol`` adopted as written and an empty library; at ``gather.search``
    when searching is on."""
    flow = ProjectFlow.create(root, slug, "Eval: replication", "scoping")
    flow.approve("project", by=AUTO)
    flow.start_drafting("scoping", by=STAND_IN)
    flow.store.write_version("protocol", protocol)
    flow.submit("scoping", by=STAND_IN)
    flow.approve("scoping", by=AUTO)
    skip_step(flow, "gather.upload")
    return flow


def _projects(
    root: Path, name: str, protocol: str, papers: Sequence[Record]
) -> tuple[ProjectFlow, ProjectFlow]:
    """``<name>-query``, with an empty library so no included study is a seed, and
    ``<name>-screen``, whose library is ``papers``."""
    query = _start(root, f"{name}-query", protocol)
    screen = _start(root, f"{name}-screen", protocol)
    for r in papers:
        screen.store.write_paper(
            PaperRecord(
                id=r.id,
                title=r.title,
                abstract=r.abstract or None,
                year=r.year,
                doi=r.doi,
                external_ids={"openalex": r.id},
                source="synergy",
            )
        )
    return query, screen


class _Plan(BaseModel):
    """One review's inputs, checked before anything is written, and its estimates."""

    model_config = ConfigDict(frozen=True)

    name: str
    review: Review
    protocol: str
    records: int
    papers: tuple[Record, ...]
    """Every included study, then the sample of the excluded ones."""
    texts: tuple[tuple[bool, str], ...] = ()
    """Whether it was included, and the title and abstract, of every record of the review: what
    the plan's breadth is measured on (#678)."""
    estimates: tuple[EstimateCheck, ...] = ()


def _estimates(
    flows: Sequence[ProjectFlow], tracker: CostTracker, runtime: str, model: str
) -> tuple[EstimateCheck, ...]:
    """The H13-5 estimates of the query agent's and the screening's runs (nothing spent yet)."""
    out = []
    for flow, run in zip(flows, ("gather.search", "filter"), strict=True):
        e = estimate_run(flow.store, run, tracker, runtime=runtime, model=model)
        low, high = e.estimates[0].low_usd, e.estimates[0].high_usd
        out.append(
            EstimateCheck(
                run=run,
                items=e.items,
                source=e.source,
                low_usd=low,
                high_usd=high,
                spent_usd=0.0,
                inside=inside(0.0, low, high),
            )
        )
    return tuple(out)


def run_replication(
    root: Path,
    folder: Path,
    keys: Sequence[str],
    runtime_for: RuntimeFactory,
    *,
    slug: str = "eval-replication",
    model: str = DEFAULT_MODEL,
    seed: int = 0,
    sample: int = DEFAULT_SAMPLE,
    max_usd: float = DEFAULT_MAX_USD,
    preflight: Callable[[], None] | None = None,
) -> ReplicationResult:
    """Run the eval (see the module doc) on the reviews ``keys`` from their cached records, each
    in two new projects ``<slug>-<key>-query`` and ``<slug>-<key>-screen``.

    A failure part way stops the run; the result has the reviews that finished, and ``stopped``.

    Raises:
        EvalError: the inputs are wrong, a project exists, a review's records are not fetched,
            or the estimate's high end is above ``max_usd``; nothing is written.
    """
    if not auto_approve_enabled():
        raise EvalError("the eval approves as 'auto': set LITERATE_AUTO_APPROVE=1")
    if not query_agent_available():
        raise EvalError(QUERY_AGENT_REMOVED)
    if not keys:
        raise EvalError("no reviews to evaluate")
    if len(set(keys)) != len(keys):
        raise EvalError(f"a review is named twice: {', '.join(keys)}")
    plans = []
    for key in keys:
        name = f"{slug}-{key.lower().replace('_', '-')}"
        for project in (f"{name}-query", f"{name}-screen"):
            try:
                validate_slug(project)
            except InvalidNameError as exc:
                raise EvalError(f"bad project slug: {exc}") from exc
            if (root / project).exists():
                raise EvalError(f"project {project} exists; the eval never overwrites")
        review, protocol = load_review(folder, key)
        path = folder / f"{key}.jsonl"
        if not path.is_file():
            raise EvalError(f"{path} is missing: fetch it first (--fetch)")
        records = read_records(path)
        papers = [r for r in records if r.included] + sample_excluded(records, sample, seed, key)
        plans.append(
            _Plan(
                name=name,
                review=review,
                protocol=protocol,
                records=len(records),
                papers=tuple(papers),
                texts=tuple((r.included, f"{r.title}\n{r.abstract}") for r in records),
            )
        )
    if preflight is not None:
        preflight()
    runtime_name = "unknown"
    with tempfile.TemporaryDirectory() as scratch:  # estimated on copies: nothing kept
        for i, plan in enumerate(plans):
            flows = _projects(Path(scratch), plan.name, plan.protocol, plan.papers)
            tracker = CostTracker(flows[1].store)
            runtime_name = getattr(runtime_for(tracker), "name", "unknown")
            estimates = _estimates(flows, tracker, runtime_name, model)
            plans[i] = plan.model_copy(update={"estimates": estimates})
    low = round(sum(e.low_usd for p in plans for e in p.estimates), 6)
    high = round(sum(e.high_usd for p in plans for e in p.estimates), 6)
    if high > max_usd + 1e-9:
        raise EvalError(f"the estimate is ${low:.2f}-${high:.2f}, above --max-usd ${max_usd:.2f}")
    started = time.perf_counter()
    budget = budget_from_env()
    trackers: list[CostTracker] = []
    done: list[ReviewResult] = []
    stopped = None

    def tracker_for(flow: ProjectFlow) -> CostTracker:
        """A tracker for ``flow`` with what is left of the one budget across the projects."""
        spent = sum(t.spent_usd for t in trackers)
        trackers.append(CostTracker(flow.store, budget_usd=max(0.0, budget - spent)))
        return trackers[-1]

    for plan in plans:
        try:
            done.append(_one(root, plan, runtime_for, tracker_for, model, seed))
            if done[-1].screening_stopped is not None:
                stopped = f"{plan.review.key}: {done[-1].screening_stopped}"
                break
        except Exception as exc:  # recorded as the reason the run stopped
            stopped = f"{plan.review.key}: {type(exc).__name__}: {exc}"
            break
    return ReplicationResult(
        slug=slug,
        model=model,
        runtime=runtime_name,
        seed=seed,
        sample=sample,
        max_usd=max_usd,
        estimate_low_usd=low,
        estimate_high_usd=high,
        reviews=tuple(done),
        total_cost_usd=round(sum(t.spent_usd for t in trackers), 6),
        wall_seconds=round(time.perf_counter() - started, 3),
        stopped=stopped,
    )


def _one(
    root: Path,
    plan: _Plan,
    runtime_for: RuntimeFactory,
    tracker_for: Callable[[ProjectFlow], CostTracker],
    model: str,
    seed: int,
) -> ReviewResult:
    """One review's finds and keeps, in its two new projects."""
    query, screen = _projects(root, plan.name, plan.protocol, plan.papers)
    tracker = tracker_for(query)
    outcome = run_query_agent(
        query, runtime_for(tracker), tracker, provider=_offline, model=model, seed=seed
    )
    if not outcome.ok or outcome.plan_version is None:
        raise EvalError(f"the query agent failed: {outcome.reason}")
    drafted = plan_from_yaml(query.store.read_version("query_plan", outcome.plan_version))
    included = {r.id: r for r in plan.papers if r.included}
    texts = {p: f"{r.title}\n{r.abstract}" for p, r in included.items()}
    _, missed = offline_recall(texts, drafted.concepts)
    screening = tracker_for(screen)
    adopted = protocol_from_yaml(plan.protocol)
    ids = [r.id for r in plan.papers]
    decided: dict[str, str | None] | None
    try:
        decided = _screen(screen, runtime_for(screening), screening, adopted, model, ids, seed)
        halted = None
    except EvalError as exc:  # the budget: the finds stand, the keeps are unknown
        decided, halted = None, f"EvalError: {exc}"
    unjudged: tuple[str, ...] | None = (
        None  # a budget stop: how many were left is not known
        if decided is None
        else tuple(r.title for r in plan.papers if decided.get(r.id) is None)
    )
    if decided is not None and all(decided.get(p) is None for p in ids):
        # nothing to divide by, but the finds are paid for: they stand, as at a budget stop (#695)
        decided, halted = None, f"EvalError: the filter agent judged none of the {len(ids)} papers"
    spent = (round(tracker.spent_usd, 6), round(screening.spent_usd, 6))
    sampled = [r.id for r in plan.papers if not r.included]
    judged = decided or {}
    return ReviewResult(
        key=plan.review.key,
        citation=plan.review.citation,
        records=plan.records,
        included=len(included),
        sampled=len(sampled),
        shares=shares(list(included), missed, sampled, decided),
        matched=_matched(plan.texts, drafted.concepts, excluded_only=False),
        matched_excluded=_matched(plan.texts, drafted.concepts, excluded_only=True),
        concepts=tuple(f"{c.name}: {' OR '.join(c.terms)}" for c in drafted.concepts),
        queries=tuple(f"{q.database}: {q.query}" for q in drafted.queries),
        missed=tuple(included[p].title for p in missed),
        dropped=tuple(r.title for p, r in included.items() if judged.get(p) not in (*KEPT, None)),
        unjudged=unjudged,
        screening_stopped=halted,
        cost_estimate=tuple(
            e.model_copy(update={"spent_usd": s, "inside": inside(s, e.low_usd, e.high_usd)})
            for e, s in zip(plan.estimates, spent, strict=True)
        ),
        cost_usd=round(sum(spent), 6),
    )
