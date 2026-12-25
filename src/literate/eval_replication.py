"""The replication eval on published systematic reviews (SPEC §6, §7 H13-13d1).

Each review is a SYNERGY dataset (asreview/synergy-dataset v1.0, CC-BY 4.0): every record the
review's search found, labelled by whether the published review included it. Its question and
criteria, written from the paper, are in ``eval/replication/<key>.yaml``; its records are fetched
once (:func:`fetch_review`) into ``eval/replication/<key>.jsonl``, which is git-ignored.

*Finds* (H13-13d1): the query agent drafts a plan from the review's protocol in a project with
an empty library (so no included study is a seed) and no database (``eval_search._offline``), and
:func:`~literate.eval_search.offline_recall` gives the share of the included studies whose title
and abstract its concept blocks match. *Keeps* and *combined* (screening an included study and a
seeded sample of the excluded ones) are the rest of H13-13d (#657).

The H13-5 estimate of every review's run comes first, on throwaway copies of the projects: the
run is refused, with nothing written, when the high end of the total is above ``max_usd``.
"""

from __future__ import annotations

import csv
import io
import json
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

from literate.connectors.base import SEARCH_ENV, searching_enabled
from literate.core.cost_estimate import estimate_run
from literate.core.flow import ProjectFlow
from literate.core.machine import auto_approve_enabled
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import ProtocolError, protocol_from_yaml, protocol_to_yaml
from literate.core.queryplan import plan_from_yaml
from literate.eval_features import DEFAULT_MODEL, EstimateCheck, inside
from literate.eval_search import _offline, offline_recall
from literate.evaluation import AUTO, STAND_IN, EvalError, RuntimeFactory, skip_step
from literate.runtime.cost import CostTracker, budget_from_env
from literate.stages.search import run_query_agent

SYNERGY_FILES = (
    "https://dataverse.nl/api/datasets/:persistentId/versions/1.0?persistentId=doi:10.34894/HE6NAQ"
)
SYNERGY_FILE = "https://dataverse.nl/api/access/datafile/{id}"
DEFAULT_MAX_USD = 1.00
REVIEWS = ("Radjenovic_2013", "Hall_2012")
"""The reviews the eval runs on by default (``decisions/663.md``)."""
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


class ReviewResult(BaseModel):
    """What the eval measured on one review."""

    model_config = ConfigDict(frozen=True)

    key: str
    citation: str
    records: int
    included: int
    finds: float | None
    """The share of the included studies the drafted concepts match."""
    matched: float | None = None
    """The share of all the review's records the concepts match: how much of what the published
    review's search found a person would still have to screen (#678). The records are already on
    the review's topic, so this overstates how broad the plan is in an open database."""
    matched_excluded: float | None = None
    """The same share among the records the review excluded."""
    concepts: tuple[str, ...]
    queries: tuple[str, ...]
    missed: tuple[str, ...]
    """Titles of the included studies the concepts miss."""
    cost_estimate: EstimateCheck
    cost_usd: float


class ReplicationResult(BaseModel):
    """What one ``eval-replication`` run measured; ``eval/results/<date>-<slug>.json``."""

    model_config = ConfigDict(frozen=True)

    slug: str
    model: str
    runtime: str
    seed: int
    max_usd: float
    estimate_low_usd: float
    estimate_high_usd: float
    reviews: tuple[ReviewResult, ...] = ()
    total_cost_usd: float = 0.0
    wall_seconds: float = 0.0
    stopped: str | None = None


def _project(root: Path, slug: str, protocol: str) -> ProjectFlow:
    """A project with ``protocol`` adopted as written and an empty library, so no included study
    is a seed; at ``gather.search`` when searching is on."""
    flow = ProjectFlow.create(root, slug, "Eval: replication", "scoping")
    flow.approve("project", by=AUTO)
    flow.start_drafting("scoping", by=STAND_IN)
    flow.store.write_version("protocol", protocol)
    flow.submit("scoping", by=STAND_IN)
    flow.approve("scoping", by=AUTO)
    skip_step(flow, "gather.upload")
    return flow


def _estimate(flow: ProjectFlow, tracker: CostTracker, runtime: str, model: str) -> EstimateCheck:
    """The H13-5 estimate of the query agent's run (nothing spent yet)."""
    e = estimate_run(flow.store, "gather.search", tracker, runtime=runtime, model=model)
    low, high = e.estimates[0].low_usd, e.estimates[0].high_usd
    return EstimateCheck(
        run="gather.search",
        items=e.items,
        source=e.source,
        low_usd=low,
        high_usd=high,
        spent_usd=0.0,
        inside=inside(0.0, low, high),
    )


def run_replication(
    root: Path,
    folder: Path,
    keys: Sequence[str],
    runtime_for: RuntimeFactory,
    *,
    slug: str = "eval-replication",
    model: str = DEFAULT_MODEL,
    seed: int = 0,
    max_usd: float = DEFAULT_MAX_USD,
    preflight: Callable[[], None] | None = None,
) -> ReplicationResult:
    """Run the eval (see the module doc) on the reviews ``keys`` from their cached records, each
    in a new project ``<slug>-<key>``.

    A failure part way stops the run; the result has the reviews that finished, and ``stopped``.

    Raises:
        EvalError: the inputs are wrong, a project exists, a review's records are not fetched,
            or the estimate's high end is above ``max_usd``; nothing is written.
    """
    if not auto_approve_enabled():
        raise EvalError("the eval approves as 'auto': set LITERATE_AUTO_APPROVE=1")
    if not searching_enabled():  # its connectors are offline all the same (_offline)
        raise EvalError(f"the query agent runs at gather.search: set {SEARCH_ENV}=on")
    if not keys:
        raise EvalError("no reviews to evaluate")
    if len(set(keys)) != len(keys):
        raise EvalError(f"a review is named twice: {', '.join(keys)}")
    plans = []
    for key in keys:
        name = f"{slug}-{key.lower().replace('_', '-')}"
        try:
            validate_slug(name)
        except InvalidNameError as exc:
            raise EvalError(f"bad project slug: {exc}") from exc
        if (root / name).exists():
            raise EvalError(f"project {name} exists; the eval never overwrites")
        review, protocol = load_review(folder, key)
        path = folder / f"{key}.jsonl"
        if not path.is_file():
            raise EvalError(f"{path} is missing: fetch it first (--fetch)")
        plans.append((name, review, protocol, read_records(path)))
    if preflight is not None:
        preflight()
    runtime_name, estimates = "unknown", []
    with tempfile.TemporaryDirectory() as scratch:  # estimated on copies: nothing kept
        for name, _, protocol, _ in plans:
            flow = _project(Path(scratch), name, protocol)
            tracker = CostTracker(flow.store)
            runtime_name = getattr(runtime_for(tracker), "name", "unknown")
            estimates.append(_estimate(flow, tracker, runtime_name, model))
    low = round(sum(e.low_usd for e in estimates), 6)
    high = round(sum(e.high_usd for e in estimates), 6)
    if high > max_usd + 1e-9:
        raise EvalError(f"the estimate is ${low:.2f}-${high:.2f}, above --max-usd ${max_usd:.2f}")
    started = time.perf_counter()
    budget = budget_from_env()
    spent, done, stopped = 0.0, [], None
    for (name, review, protocol, records), estimate in zip(plans, estimates, strict=True):
        try:
            flow = _project(root, name, protocol)
            tracker = CostTracker(flow.store, budget_usd=max(0.0, budget - spent))
            try:
                done.append(
                    _finds(flow, review, records, estimate, runtime_for, tracker, model, seed)
                )
            finally:
                spent += tracker.spent_usd
        except Exception as exc:  # recorded as the reason the run stopped
            stopped = f"{review.key}: {type(exc).__name__}: {exc}"
            break
    return ReplicationResult(
        slug=slug,
        model=model,
        runtime=runtime_name,
        seed=seed,
        max_usd=max_usd,
        estimate_low_usd=low,
        estimate_high_usd=high,
        reviews=tuple(done),
        total_cost_usd=round(spent, 6),
        wall_seconds=round(time.perf_counter() - started, 3),
        stopped=stopped,
    )


def _finds(
    flow: ProjectFlow,
    review: Review,
    records: Sequence[Record],
    estimate: EstimateCheck,
    runtime_for: RuntimeFactory,
    tracker: CostTracker,
    model: str,
    seed: int,
) -> ReviewResult:
    """One review's finds: the query agent's plan, matched offline against the included studies."""
    runtime = runtime_for(tracker)
    outcome = run_query_agent(flow, runtime, tracker, provider=_offline, model=model, seed=seed)
    if not outcome.ok or outcome.plan_version is None:
        raise EvalError(f"the query agent failed: {outcome.reason}")
    plan = plan_from_yaml(flow.store.read_version("query_plan", outcome.plan_version))
    included = {r.id: r for r in records if r.included}
    texts = {p: f"{r.title}\n{r.abstract}" for p, r in included.items()}
    finds, missed = offline_recall(texts, plan.concepts)
    every = {r.id: f"{r.title}\n{r.abstract}" for r in records}
    matched = offline_recall(every, plan.concepts)[0]
    excluded = {p: text for p, text in every.items() if p not in included}
    matched_excluded = offline_recall(excluded, plan.concepts)[0]
    cost = round(tracker.spent_usd, 6)
    return ReviewResult(
        key=review.key,
        citation=review.citation,
        records=len(records),
        included=len(included),
        finds=None if finds is None else round(finds, 4),
        matched=None if matched is None else round(matched, 4),
        matched_excluded=None if matched_excluded is None else round(matched_excluded, 4),
        concepts=tuple(f"{c.name}: {' OR '.join(c.terms)}" for c in plan.concepts),
        queries=tuple(f"{q.database}: {q.query}" for q in plan.queries),
        missed=tuple(included[p].title for p in missed),
        cost_estimate=estimate.model_copy(
            update={"spent_usd": cost, "inside": inside(cost, estimate.low_usd, estimate.high_usd)}
        ),
        cost_usd=cost,
    )
