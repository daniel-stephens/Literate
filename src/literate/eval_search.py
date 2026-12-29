"""Evals of the query agent and the gap analysis on the benchmark papers (SPEC §6, §7 H13-13b).

Both leave one topic out on purpose (:class:`Topic`, ``eval/search.yaml``):

- *query agent* (H13-1): it reads the eval protocol with the topic's categories dropped
  (:func:`drop_categories`), starts from a seed query without the topic, and its library (the seed
  papers) has none of the topic's papers. The eval asks whether it names the topic among the
  perspectives its queries miss (:func:`about`), and measures recall offline: the share of the
  include-labelled papers whose title and abstract every concept block of the plan matches
  (:func:`offline_recall`; no search API). Its pilot searches run on no database
  (:data:`LIVE_SEARCH`).
- *gap analysis* (H13-2): it reads the full protocol twice, once on the whole library and once on
  the library without the topic's papers, the planted gap. The eval asks whether the planted gap
  was found, and counts the gaps raised on the smaller library that are neither the planted one
  nor like one raised on the whole library (:func:`false_gaps`, :func:`same_gap`).

:func:`run_search_evals` builds one project per run (``<slug>-full``, ``<slug>-gap``,
``<slug>-query``) and shares the budget across them.

The query agent was taken out with searching (#973), so both evals here and
:mod:`literate.eval_replication` refuse to run (:data:`QUERY_AGENT_REMOVED`) until #974 deletes
them.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from literate.connectors.base import (
    Connector,
    ConnectorUnavailableError,
)
from literate.core.cost_estimate import estimate_run
from literate.core.flow import ProjectFlow
from literate.core.gaps import Gap, analysis_from_yaml
from literate.core.machine import auto_approve_enabled
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import ProtocolError, protocol_from_yaml
from literate.core.queryplan import Concept, normalise_title, plan_from_yaml
from literate.eval_features import DEFAULT_MODEL, EstimateCheck, inside
from literate.evaluation import (
    AUTO,
    STAND_IN,
    EvalError,
    RuntimeFactory,
    load_labels,
    load_protocol,
    paper_id_for,
)
from literate.ingest.upload import read_uploads, upload_data
from literate.runtime.cost import CostTracker, budget_from_env
from literate.stages.gaps import GapOutcome, run_gap_analysis

LIVE_SEARCH = "skipped: the eval matches the drafted queries offline and runs no database search"
"""Why recall over real search results is not measured (see ``decisions/647.md``)."""
MIN_SHARED = 2
"""Content words two gaps must share to count as the same gap (:func:`same_gap`)."""
_STOP = frozenset(
    {"about", "across", "among", "between", "from", "into", "more", "most", "other", "over"}
    | {"such", "that", "their", "these", "this", "those", "very", "what", "which", "with"}
    | {"within", "without", "papers", "paper", "studies", "study", "work", "works", "library"}
)


class Topic(BaseModel):
    """The topic both evals leave out: its name, the PDFs that cover it, the terms that say a
    perspective or gap is about it, the protocol categories naming it, and a seed query without
    it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    files: tuple[str, ...]
    match: tuple[str, ...]
    drop_categories: dict[str, tuple[str, ...]] = {}
    seed_query: str


QUERY_AGENT_REMOVED = (
    "the query agent was taken out with searching (#973): this eval cannot run, and #974 deletes it"
)
"""Why :func:`run_search_evals` and :func:`~literate.eval_replication.run_replication` refuse."""


def query_agent_available() -> bool:
    """Whether the query agent can run: never since #973 (it went with ``stages/search.py``)."""
    return False


def run_query_agent(flow: ProjectFlow, *args: Any, **kwargs: Any) -> Any:
    """Stands in for the query agent taken out in #973, so the evals still import: always refuses.

    Raises:
        EvalError: always, with :data:`QUERY_AGENT_REMOVED`.
    """
    raise EvalError(QUERY_AGENT_REMOVED)


def load_topic(path: Path) -> Topic:
    """The eval file's topic.

    Raises:
        EvalError: the file cannot be read or is not a topic.
    """
    try:
        return Topic.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise EvalError(f"cannot read the topic {path}: {exc}") from exc


def drop_categories(protocol: str, drop: Mapping[str, Sequence[str]]) -> str:
    """``protocol`` (canonical YAML) with the categories in ``drop`` removed from its questions.

    Raises:
        EvalError: a question or category is not in the protocol, or the result is no protocol.
    """
    data = yaml.safe_load(protocol)
    questions = {q["id"]: q for q in data.get("questions", [])}
    for qid, names in drop.items():
        if qid not in questions or not set(names) <= set(questions[qid].get("categories", [])):
            raise EvalError(f"the protocol has no question {qid} with categories {list(names)}")
        questions[qid]["categories"] = [c for c in questions[qid]["categories"] if c not in names]
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    try:
        protocol_from_yaml(text)
    except ProtocolError as exc:
        raise EvalError(f"dropping the categories breaks the protocol: {exc}") from exc
    return text


def term_in(text: str, term: str) -> bool:
    """Whether ``term`` is in ``text`` as whole words (both normalised as titles are), its last
    word also in the plural (``-s``, ``-es``), as the databases stem; a term ending in ``*``
    matches any word it starts. Quotes around a term (``"novel*"``) are dropped first."""
    term = term.strip().strip("\"'")
    stem = normalise_title(term.rstrip("*"))
    if not stem:
        return False
    tail = "" if term.endswith("*") else r"(?:e?s)?\b"
    return re.search(rf"\b{re.escape(stem)}{tail}", normalise_title(text)) is not None


def concepts_match(text: str, concepts: Sequence[Concept]) -> bool:
    """Whether every concept block has a term in ``text``: what the plan's queries AND and OR."""
    return bool(concepts) and all(any(term_in(text, t) for t in c.terms) for c in concepts)


def offline_recall(
    papers: Mapping[str, str], concepts: Sequence[Concept]
) -> tuple[float | None, tuple[str, ...]]:
    """The share of ``papers`` (id to title and abstract) the concept blocks match, and the ids
    they miss; ``None`` without papers."""
    missed = tuple(p for p, text in papers.items() if not concepts_match(text, concepts))
    return ((len(papers) - len(missed)) / len(papers) if papers else None), missed


def about(text: str, match: Iterable[str]) -> bool:
    """Whether ``text`` holds a word starting with one of ``match``."""
    return any(term_in(text, f"{m}*") for m in match)


def gap_text(gap: Gap) -> str:
    """What a gap says it is about: what is missing, why, and its search terms (not the
    evidence, which counts what the library has)."""
    return " ".join([gap.missing, gap.why, *gap.terms])


def _words(gap: Gap) -> set[str]:
    words = normalise_title(" ".join([gap.missing, *gap.terms])).split()
    return {w[:5] for w in words if len(w) >= 4 and w not in _STOP}


def same_gap(a: Gap, b: Gap) -> bool:
    """Whether two gaps share :data:`MIN_SHARED` content words (words of four letters or more,
    compared on their first five) in what is missing and their terms."""
    return len(_words(a) & _words(b)) >= MIN_SHARED


def false_gaps(planted: Sequence[Gap], full: Sequence[Gap], match: Iterable[str]) -> list[str]:
    """Ids of the gaps raised on the planted library that are not about the planted topic and
    not like any gap raised on the full library."""
    terms = tuple(match)
    return [
        g.id
        for g in planted
        if not about(gap_text(g), terms) and not any(same_gap(g, f) for f in full)
    ]


class QueryResult(BaseModel):
    """The query-agent eval: the perspectives named, whether the left-out one is among them, and
    the offline recall over the include-labelled papers and over the left-out ones."""

    model_config = ConfigDict(frozen=True)

    concepts: tuple[Concept, ...]
    queries: tuple[str, ...]
    perspectives: tuple[str, ...]
    named: tuple[str, ...]
    """The perspectives about the left-out topic."""
    perspective_named: bool
    recall: float | None
    missed: tuple[str, ...]
    """Titles of the include-labelled papers the concepts miss."""
    left_out_recall: float | None
    live_search: str = LIVE_SEARCH
    cost_usd: float


class GapResult(BaseModel):
    """The gap-analysis eval: both analyses, the planted gap found or not, and the false gaps."""

    model_config = ConfigDict(frozen=True)

    full: tuple[str, ...]
    planted: tuple[str, ...]
    """Each gap as ``"<id> (<kind>): <missing>"``."""
    found: tuple[str, ...]
    """Ids of the planted library's gaps about the left-out topic. A gap is about the topic when
    its ``missing`` text, its ``why`` or its search ``terms`` have one of the topic's ``match``
    terms, so a gap that names the topic only in its rationale or its terms counts as found
    (``decisions/645.md``)."""
    gap_found: bool
    in_full: bool
    """Whether the full library's analysis also raised the topic (then finding it says less)."""
    false_gaps: tuple[str, ...]
    cost_usd: float


class SearchEvalResult(BaseModel):
    """What one ``eval-search`` run measured; ``eval/results/<date>-<slug>.json``."""

    model_config = ConfigDict(frozen=True)

    slug: str
    model: str
    runtime: str
    seed: int
    papers: int
    topic: Topic
    stand_in: str = STAND_IN
    gaps: GapResult | None = None
    query: QueryResult | None = None
    cost_estimate: tuple[EstimateCheck, ...] = ()
    total_cost_usd: float = 0.0
    wall_seconds: float = 0.0
    stopped: str | None = None
    note: str | None = None
    """Anything a person must know about how the file was made (for example a rescoring)."""


def _offline(name: str) -> Connector:
    raise ConnectorUnavailableError(f"{name}: the eval searches no database ({LIVE_SEARCH})")


def _project(root: Path, slug: str, protocol: str, pdfs: Sequence[Path]) -> ProjectFlow:
    flow = ProjectFlow.create(root, slug, "Eval: query agent and gap analysis", "scoping")
    flow.approve("project", by=AUTO)
    flow.start_drafting("scoping", by=STAND_IN)
    flow.store.write_version("protocol", protocol)  # adopted as written: no scoping run
    flow.submit("scoping", by=STAND_IN)
    flow.approve("scoping", by=AUTO)
    upload_data(flow, read_uploads(flow, list(pdfs)), STAND_IN)
    flow.approve("gather.upload", by=AUTO)  # now at gather.search
    return flow


def _gaps(flow: ProjectFlow, outcome: GapOutcome) -> tuple[Gap, ...]:
    """The gaps of the analysis ``outcome`` just recorded in ``flow`` (its own version).

    Raises:
        EvalError: the analysis failed (the run records it as the reason it stopped).
    """
    if not outcome.ok or outcome.version is None:
        raise EvalError(f"the gap analysis failed: {outcome.reason}")
    return analysis_from_yaml(flow.store.read_version("gap_analysis", outcome.version)).gaps


def _line(gap: Gap) -> str:
    return f"{gap.id} ({gap.kind}): {gap.missing}"


def run_search_evals(
    root: Path,
    pdfs: list[Path],
    labels: Path,
    protocol: Path,
    topic_file: Path,
    runtime_for: RuntimeFactory,
    *,
    slug: str = "eval-search",
    model: str = DEFAULT_MODEL,
    seed: int = 0,
    preflight: Callable[[], None] | None = None,
) -> SearchEvalResult:
    """Run the two evals (see the module doc) in new projects named from ``slug``.

    A failure part way stops the run; the result has the sections that finished, and ``stopped``.

    Raises:
        EvalError: the inputs are wrong or a project exists; nothing is written.
    """
    if not auto_approve_enabled():
        raise EvalError("the eval approves as 'auto': set LITERATE_AUTO_APPROVE=1")
    if not query_agent_available():
        raise EvalError(QUERY_AGENT_REMOVED)
    slugs = {part: f"{slug}-{part}" for part in ("full", "gap", "query")}
    for name in slugs.values():
        try:
            validate_slug(name)
        except InvalidNameError as exc:
            raise EvalError(f"bad project slug: {exc}") from exc
        if (root / name).exists():
            raise EvalError(f"project {name!r} exists; the eval never overwrites")
    if not pdfs:
        raise EvalError("no PDFs to evaluate")
    topic = load_topic(topic_file)
    unknown = sorted(set(topic.files) - {p.name for p in pdfs})
    if unknown:
        raise EvalError(f"the topic names PDFs that are not in the papers: {', '.join(unknown)}")
    ids = {pdf.name: paper_id_for(pdf) for pdf in pdfs}
    rows, _ = load_labels(labels, ids)
    fixed, _ = load_protocol(protocol)
    reduced = drop_categories(fixed, topic.drop_categories)
    if preflight is not None:
        preflight()
    started = time.perf_counter()
    budget = budget_from_env()
    trackers: list[CostTracker] = []
    result: dict[str, Any] = {
        "slug": slug,
        "model": model,
        "runtime": "unknown",
        "seed": seed,
        "papers": len(pdfs),
        "topic": topic,
    }

    def tracker_for(flow: ProjectFlow) -> CostTracker:
        """A tracker for ``flow`` with what is left of the one budget across the projects."""
        spent = sum(t.spent_usd for t in trackers)
        trackers.append(CostTracker(flow.store, budget_usd=max(0.0, budget - spent)))
        return trackers[-1]

    try:
        kept = [p for p in pdfs if p.name not in topic.files]
        full = _project(root, slugs["full"], fixed, pdfs)
        stops: list[str] = []
        try:  # the two sections are independent: a failure in one keeps the other
            query = _project(root, slugs["query"], reduced, kept)
            runtime = runtime_for(tracker := tracker_for(query))
            result["runtime"] = getattr(runtime, "name", "unknown")
            estimate = estimate_run(
                query.store, "gather.search", tracker, runtime=result["runtime"], model=model
            )
            outcome = run_query_agent(
                query,
                runtime,
                tracker,
                provider=_offline,
                request=f"Start from this seed query and build on it:\n{topic.seed_query}",
                model=model,
                seed=seed,
            )
            spent = round(outcome.cost_usd, 6)
            result["cost_estimate"] = (
                EstimateCheck(
                    run="gather.search",
                    items=estimate.items,
                    source=estimate.source,
                    low_usd=estimate.estimates[0].low_usd,
                    high_usd=estimate.estimates[0].high_usd,
                    spent_usd=spent,
                    inside=inside(
                        spent, estimate.estimates[0].low_usd, estimate.estimates[0].high_usd
                    ),
                ),
            )
            if not outcome.ok or outcome.plan_version is None:
                raise EvalError(f"the query agent failed: {outcome.reason}")
            plan = plan_from_yaml(query.store.read_version("query_plan", outcome.plan_version))
            texts = {p: _paper_text(full, p) for p, decision, _, _ in rows if decision == "include"}
            recall, missed = offline_recall(texts, plan.concepts)
            left = {ids[f] for f in topic.files}
            left_recall, _ = offline_recall(
                {p: t for p, t in texts.items() if p in left}, plan.concepts
            )
            named = tuple(
                p.name
                for p in plan.perspectives
                if about(" ".join([p.name, p.why, *p.terms]), topic.match)
            )
            result["query"] = QueryResult(
                concepts=plan.concepts,
                queries=tuple(f"{q.database}: {q.query}" for q in plan.queries),
                perspectives=tuple(f"{p.kind}: {p.name}" for p in plan.perspectives),
                named=named,
                perspective_named=bool(named),
                recall=recall,
                missed=tuple(full.store.read_paper(p).title for p in missed),
                left_out_recall=left_recall,
                cost_usd=spent,
            )
        except Exception as exc:
            stops.append(f"{type(exc).__name__}: {exc}")
        try:
            # the gap section second; a failure here keeps the query section's result
            runtime = runtime_for(tracker := tracker_for(full))
            whole = run_gap_analysis(full, runtime, tracker, model=model, seed=seed)
            full_gaps = _gaps(full, whole)
            gap = _project(root, slugs["gap"], fixed, kept)
            runtime = runtime_for(tracker := tracker_for(gap))
            part = run_gap_analysis(gap, runtime, tracker, model=model, seed=seed)
            planted = _gaps(gap, part)
            found = tuple(g.id for g in planted if about(gap_text(g), topic.match))
            result["gaps"] = GapResult(
                full=tuple(_line(g) for g in full_gaps),
                planted=tuple(_line(g) for g in planted),
                found=found,
                gap_found=bool(found),
                in_full=any(about(gap_text(g), topic.match) for g in full_gaps),
                false_gaps=tuple(false_gaps(planted, full_gaps, topic.match)),
                cost_usd=round(whole.cost_usd + part.cost_usd, 6),
            )
        except Exception as exc:
            stops.append(f"{type(exc).__name__}: {exc}")
        if stops:
            result["stopped"] = "; ".join(stops)
    except Exception as exc:  # recorded as the reason the run stopped
        result["stopped"] = f"{type(exc).__name__}: {exc}"
    result["total_cost_usd"] = round(sum(t.spent_usd for t in trackers), 6)
    result["wall_seconds"] = round(time.perf_counter() - started, 3)
    return SearchEvalResult.model_validate(result)


def _paper_text(flow: ProjectFlow, paper_id: str) -> str:
    """A paper's title and abstract; the start of its first page when ingest found no abstract."""
    paper = flow.store.read_paper(paper_id)
    abstract = paper.abstract
    if not (abstract and abstract.strip()):
        pages = flow.store.read_pages(paper_id)
        abstract = pages[0].text[:3000] if pages else ""
    return f"{paper.title}\n{abstract}"
