"""The evaluation run on the benchmark papers (SPEC §6, backlog H4-5).

:func:`run_eval` builds a scoping project from PDFs and drives the whole pipeline with
``LITERATE_AUTO_APPROVE=1``: scoping on the fixed eval question, the upload, search and snowball
skipped (upload is the source), the filter calibrated against provisional labels, the review, and
the synthesis when its approval is allowed. Every approval is by ``auto``. Labels, checks and
verifications are recorded by :data:`STAND_IN`, which stands in for the person and is never
mistaken for one in the results. A failed stage or a refused approval stops the run there, and
the metrics of what ran are still computed.

The run can keep its project in another store than the folder store (``store_type``): the Django
server's Postgres store, for the port-parity eval (H10-8). :func:`parity_differences` compares two
runs: the counts must be the same, and the rates within run-to-run noise (:data:`RATE_NOISE`).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from literate.core.answers import (
    adopted_questions,
    answer_checks_due,
    current_answers,
    latest_agent_answers,
    latest_human_answers,
    review_calibration_sample,
)
from literate.core.calibration import agreement, cohen_kappa
from literate.core.decisions import (
    included_papers,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import auto_approve_enabled
from literate.core.models import Event
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import ProtocolError, protocol_from_yaml, protocol_to_yaml
from literate.core.review_types import DECISION_VALUES
from literate.core.store import ProjectExistsError
from literate.core.store_api import Store
from literate.ingest.ingest import paper_id_for as ingest_paper_id
from literate.ingest.upload import read_uploads, upload_data
from literate.runtime.base import AgentRuntime
from literate.runtime.cost import CostTracker
from literate.stages.filter import run_filter
from literate.stages.review import run_review
from literate.stages.scoping import run_scoping
from literate.stages.synthesis import SynthesisOutcome, run_synthesis

STAND_IN = "eval-provisional"
"""Records the provisional labels and checks in place of a person (SPEC §6)."""
AUTO = "auto"
EVAL_SKIPPED = "eval.skipped"
QUESTION = (
    "How are large language models evaluated on multi-step reasoning and investigation over "
    "long documents or narratives?"
)
"""The eval's review question (SPEC §6, DECISIONS)."""

RuntimeFactory = Callable[[CostTracker], AgentRuntime]

PARITY_COUNTS = ("papers", "labels", "reached", "filter_compared", "protocol")
"""What two runs of the eval on the same papers must agree on whatever the model answers: how far
the run got, and how many papers and labels it handled. (Not the words of why a run stopped: they
name the papers a live model happened to get wrong.)"""
RATE_NOISE = {"quote_check_rate": 0.2, "filter_agreement": 0.23, "answers_filled": 0.1}
"""How far a rate may differ between two live runs of the same eval and still be run-to-run noise.
From the spread of the runs on the fixed protocol in ``eval/results/`` (2026-10-20 to 2026-11-02):
the quote-check rate ran from 0.81 to 1.0; filter agreement moves by 0.11 for each of the nine
papers, and two papers is the most two like runs differed by; answers filled ran from 0.96 to
1.0."""


CLAIM_MARKS = (0.10, 0.05)
"""The unsupported-claims pass marks when no file gives them: the most quotes not found and the
most unquoted claims, as shares (``eval/claims.yaml``, decisions/651.md)."""


class EvalError(ValueError):
    """The eval cannot start: auto-approval off, the project exists, or bad inputs."""


class ClaimRates(BaseModel):
    """The unsupported-claims section (SPEC §6, H13-13c), with each rate measured as far as the
    run got. Its denominator is the quotes that were checked (the four check buckets); the eval's
    ``quote_check_rate`` divides by every found answer, so an answer with no check counts there
    and not here. ``unfound_quote_rate``: the share of the extraction answers' quotes (found agent
    answers of included papers) whose quote check found them nowhere in the paper (``not_found``;
    a quote on another page is in its source); measured once extraction ran, even if the run then
    stopped at review. ``unquoted_claim_rate``: the share of the report's claims (theme,
    contradiction and prose citations) with no found quote, from the H13-10 checks made when the
    synthesis wrote its report; ``None`` until it did, with ``claims_reason`` saying why. Each rate
    passes or fails on its own; a rate not measured has a pass of ``None``, never ``True``."""

    model_config = ConfigDict(frozen=True)

    quotes: int
    quotes_not_found: int
    unfound_quote_rate: float | None
    max_unfound_quote_rate: float
    unfound_quotes_passed: bool | None
    claims: int = 0
    claims_unquoted: int = 0
    unquoted_claim_rate: float | None = None
    max_unquoted_claim_rate: float
    unquoted_claims_passed: bool | None = None
    claims_reason: str | None = None
    """Why ``unquoted_claim_rate`` was not measured."""


def claim_rates(
    quote_checks: dict[str, int],
    synthesis: SynthesisOutcome | None,
    marks: tuple[float, float] = CLAIM_MARKS,
    *,
    reached: str = "synthesis",
) -> ClaimRates:
    """The unsupported-claims section from the extraction answers' ``quote_checks`` (counts by
    check, as :class:`EvalResult` has them) and, when it wrote a report, the ``synthesis`` run's
    checks; against ``marks`` (the most unfound quotes and the most unquoted claims, as shares).
    ``reached`` is the checkpoint the run stopped at, named when synthesis did not run."""
    quotes, not_found = sum(quote_checks.values()), quote_checks.get("not_found", 0)
    unfound = not_found / quotes if quotes else None
    claims = synthesis.citations_checked if synthesis is not None else 0
    untraced = synthesis.citations_untraced if synthesis is not None else 0
    unquoted = untraced / claims if claims else None
    reason = None
    if synthesis is None:
        reason = f"the run stopped at {reached}, before synthesis wrote a report"
    elif not claims:
        reason = "the report cites no paper"
    return ClaimRates(
        quotes=quotes,
        quotes_not_found=not_found,
        unfound_quote_rate=unfound,
        max_unfound_quote_rate=marks[0],
        unfound_quotes_passed=None if unfound is None else unfound <= marks[0],
        claims=claims,
        claims_unquoted=untraced,
        unquoted_claim_rate=unquoted,
        max_unquoted_claim_rate=marks[1],
        unquoted_claims_passed=None if unquoted is None else unquoted <= marks[1],
        claims_reason=reason,
    )


def load_claim_marks(path: Path) -> tuple[float, float]:
    """The pass marks of ``eval/claims.yaml``: ``max_unfound_quote_rate`` and
    ``max_unquoted_claim_rate``, each a share from 0 to 1.

    Raises:
        EvalError: the file cannot be read or a mark is missing or out of range.
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise EvalError(f"cannot read the claim marks {path}: {exc}") from exc
    marks = []
    for key in ("max_unfound_quote_rate", "max_unquoted_claim_rate"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
            raise EvalError(f"{path}: {key} must be a number from 0 to 1")
        marks.append(float(value))
    return marks[0], marks[1]


class EvalResult(BaseModel):
    """What one eval run did and measured; written as ``eval/results/<date>.json``."""

    model_config = ConfigDict(frozen=True)

    slug: str
    question: str
    papers: int
    labels: int
    labels_provisional: bool
    reached: str
    """The last checkpoint the run got to."""
    stopped: str | None = None
    """Why the run stopped early, if it did."""
    quote_check_rate: float | None = None
    quote_checks: dict[str, int] = {}
    filter_agreement: float | None = None
    filter_kappa: float | None = None
    filter_compared: int = 0
    answers_filled: float | None = None
    cost_by_stage: dict[str, float] = {}
    total_cost_usd: float = 0.0
    wall_seconds: dict[str, float] = {}
    total_wall_seconds: float = 0.0
    stand_in: str = STAND_IN
    protocol: str = "drafted"
    """``drafted`` (the run screened against its own scoping draft) or ``fixed:<file>`` with
    `` (provisional)`` when the eval adopted a protocol file (H6-9)."""
    drafted_criteria: list[str] = []
    """The inclusion and exclusion criteria the run's scoping drafted, as ``I1: text`` lines."""
    claims: ClaimRates | None = None
    """The unsupported-claims section (:func:`claim_rates`)."""
    note: str | None = None
    """How the result was made, when not by one run as it went (a rescoring)."""


def load_protocol(path: Path) -> tuple[str, bool]:
    """A protocol file for the eval as canonical protocol YAML, and its ``provisional`` flag.

    The file is a protocol (``questions.vNNN.yaml`` form) with an optional top-level
    ``provisional: true``, checked here before the eval creates anything.

    Raises:
        EvalError: the file cannot be read or is not a valid protocol.
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise EvalError(f"cannot read the protocol {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise EvalError(f"{path} must be a protocol mapping")
    provisional = data.pop("provisional", False)
    if not isinstance(provisional, bool):
        raise EvalError(f"{path}: provisional must be true or false")
    try:
        protocol = protocol_from_yaml(yaml.safe_dump(data, sort_keys=False))
    except ProtocolError as exc:
        raise EvalError(f"{path} is not a valid protocol: {exc}") from exc
    return protocol_to_yaml(protocol), provisional


def load_labels(path: Path, papers: dict[str, str]) -> tuple[list[tuple[str, str, str, str]], bool]:
    """The rows ``(paper_id, decision, criterion, reason)`` of a labels file, and its flag.

    Each label names its paper by ``paper`` (library id) or ``file`` (a PDF name in ``papers``,
    which maps file names to ids). ``criterion`` must be ``manual`` or left out: the protocol's
    criterion ids are only known after the eval's own scoping run. Every label is checked here,
    before the eval creates anything.

    Raises:
        EvalError: the file cannot be read, or a label is malformed or names an unknown paper.
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise EvalError(f"cannot read the labels {path}: {exc}") from exc
    labels = data.get("labels") if isinstance(data, dict) else None
    if not isinstance(labels, list) or not labels:
        raise EvalError(f"{path} must have a non-empty 'labels' list")
    rows = []
    for number, row in enumerate(labels, start=1):
        if not isinstance(row, dict):
            raise EvalError(f"{path}: label {number} is not a mapping")
        if "file" in row:
            if str(row["file"]) not in papers:
                raise EvalError(f"{path}: label {number} names an unknown file {row['file']!r}")
            paper = papers[str(row["file"])]
        elif "paper" in row:
            paper = str(row["paper"])
        else:
            raise EvalError(f"{path}: label {number} needs a paper or a file")
        if not all(isinstance(row.get(k), str) for k in ("decision", "reason")):
            raise EvalError(f"{path}: label {number} needs text for decision and reason")
        if row["decision"] not in DECISION_VALUES:
            raise EvalError(
                f"{path}: label {number} decision must be one of {', '.join(DECISION_VALUES)}"
            )
        if paper not in papers.values():
            raise EvalError(f"{path}: label {number} names a paper that is not among the PDFs")
        if row.get("criterion") not in (None, "manual"):
            raise EvalError(
                f"{path}: label {number}: criterion must be 'manual' or left out; the protocol's "
                f"criterion ids are only known after the eval's scoping run"
            )
        criterion = row.get("criterion")
        rows.append(
            (
                paper,
                row["decision"],
                "manual" if criterion is None else str(criterion),
                row["reason"],
            )
        )
    return rows, bool(data.get("provisional", False))


def paper_id_for(pdf: Path) -> str:
    """The id ingestion gives ``pdf`` (:func:`literate.ingest.ingest.paper_id_for`)."""
    return ingest_paper_id(pdf.read_bytes())


def run_eval(
    root: Path,
    pdfs: list[Path],
    labels: Path,
    runtime_for: RuntimeFactory,
    *,
    slug: str = "eval-benchmarks",
    question: str = QUESTION,
    model: str | None = None,
    budget_usd: float | None = None,
    preflight: Callable[[], None] | None = None,
    protocol: Path | None = None,
    store_type: type[Store] | None = None,
    after_job: Callable[[], None] | None = None,
    claim_marks: tuple[float, float] = CLAIM_MARKS,
) -> EvalResult:
    """Run the pipeline on ``pdfs`` and measure it (see the module doc).

    ``store_type`` is the store the project is kept in (the folder store by default); with another
    store, ``root`` is where it keeps its file bytes. ``after_job`` runs at the end of each ingest
    job, on its thread (the Postgres store closes that thread's database connection there).
    ``claim_marks`` are the unsupported-claims pass marks (:func:`claim_rates`).

    Raises:
        EvalError: ``LITERATE_AUTO_APPROVE`` is not ``1``, the project ``slug`` exists, there are
            no PDFs, or the labels or the ``protocol`` file are invalid. Nothing is written.
            ``preflight`` runs next, also before anything is written, and its exceptions
            propagate.
    """
    if not auto_approve_enabled():
        raise EvalError("the eval approves as 'auto': set LITERATE_AUTO_APPROVE=1")
    try:
        validate_slug(slug)
    except InvalidNameError as exc:
        raise EvalError(f"bad project slug: {exc}") from exc
    taken = f"project {slug!r} exists; the eval never overwrites, choose another slug"
    if store_type is None and (root / slug).exists():
        raise EvalError(taken)
    if not pdfs:
        raise EvalError("no PDFs to evaluate")
    by_file = {pdf.name: paper_id_for(pdf) for pdf in pdfs}
    rows, provisional = load_labels(labels, by_file)
    fixed = load_protocol(protocol) if protocol is not None else None
    adopted = "drafted"
    if protocol is not None and fixed is not None:  # both or neither; the check narrows types
        file_question = protocol_from_yaml(fixed[0]).review_question
        if " ".join(file_question.split()) != " ".join(question.split()):
            raise EvalError(
                f"{protocol} asks {file_question!r}, but the eval measures {question!r}; "
                "they must be the same question"
            )
        adopted = f"fixed:{protocol}" + (" (provisional)" if fixed[1] else "")
    drafted: list[str] = []
    if preflight is not None:
        preflight()  # e.g. the runtime can be built: fail before a project exists
    try:
        flow = ProjectFlow.create(
            root, slug, "Eval: benchmark papers", "scoping", store_type=store_type
        )
    except ProjectExistsError as exc:  # another store says so when it is asked to create it
        raise EvalError(taken) from exc
    store = flow.store
    tracker = (
        CostTracker(store) if budget_usd is None else CostTracker(store, budget_usd=budget_usd)
    )
    runtime = runtime_for(tracker)
    walls: dict[str, float] = {}
    started = time.perf_counter()
    stopped: str | None = None
    reported: list[SynthesisOutcome] = []

    def timed(stage: str, step: Callable[[], str | None]) -> str | None:
        begin = time.perf_counter()
        try:
            return step()
        except Exception as exc:  # recorded as the reason the run stopped
            return f"{type(exc).__name__}: {exc}"
        finally:
            walls[stage] = round(walls.get(stage, 0.0) + time.perf_counter() - begin, 3)

    def approve(checkpoint: str) -> str | None:
        flow.approve(checkpoint, by=AUTO)
        return None

    def scoping() -> str | None:
        flow.approve("project", by=AUTO)
        request = f"The review question is fixed for this evaluation: {question}"
        outcome = run_scoping(flow, runtime, tracker, request=request, model=model)
        if not outcome.ok:
            return f"scoping failed: {outcome.reason}"
        if outcome.protocol_version is None:  # a completed scoping run always writes one
            return "scoping wrote no protocol version"
        draft = protocol_from_yaml(store.read_version("protocol", outcome.protocol_version))
        drafted.extend(f"{c.id}: {c.text}" for c in (*draft.inclusion, *draft.exclusion))
        if fixed is not None:  # screen and review against the fixed protocol (H6-9)
            flow.edit_protocol(fixed[0], by=STAND_IN)
        return None

    def upload() -> str | None:
        upload_data(flow, read_uploads(flow, list(pdfs)), STAND_IN, after_job=after_job)
        return None

    def filtering() -> str | None:
        flow.decide(rows, by=STAND_IN)
        outcome = run_filter(flow, runtime, tracker, model=model)
        if not outcome.ok:
            return _labelled(outcome.stop_reason, outcome.reason)
        due = _agent_only(flow)
        if due:
            flow.confirm(due, by=STAND_IN)
        return None

    def reviewing() -> str | None:
        for _ in range(2):  # the calibration pause, then the rest
            outcome = run_review(flow, runtime, tracker, model=model)
            if outcome.stop_reason != "needs_verification":
                break
            _verify_papers(flow, set(outcome.missing))
        if not outcome.ok:
            return _labelled(outcome.stop_reason, outcome.reason)
        _verify_papers(flow, set(review_calibration_sample(store)))  # an all-sample library
        for paper, question in answer_checks_due(store):  # failed quotes
            flow.verify(paper, question, by=STAND_IN)
        return None

    def synthesising() -> str | None:
        outcome = run_synthesis(flow, runtime, tracker, model=model)
        if outcome.ok:
            reported[:] = [outcome]
        return None if outcome.ok else f"synthesis failed: {outcome.reason}"

    steps: list[tuple[str, Callable[[], str | None]]] = [
        ("scoping", scoping),
        ("scoping", lambda: approve("scoping")),
        ("gather.upload", upload),
        ("gather.upload", lambda: approve("gather.upload")),
        ("gather.search", lambda: skip_step(flow, "gather.search")),
        ("gather.snowball", lambda: skip_step(flow, "gather.snowball")),
        ("filter", filtering),
        ("filter", lambda: approve("filter")),
        ("review", reviewing),
        ("review", lambda: approve("review")),
        ("synthesis", synthesising),
        ("synthesis", lambda: approve("synthesis")),
    ]
    for stage, step in steps:
        problem = timed(stage, step)
        if problem is not None:
            stopped = f"{stage}: {problem}"
            break
    machine = flow.machine
    result = _measure(
        flow,
        rows,
        provisional,
        question,
        len(pdfs),
        reached=machine.current_checkpoint,
        stopped=stopped,
        walls=walls,
        total=round(time.perf_counter() - started, 3),
    )
    synthesis = reported[0] if reported else None
    claims = claim_rates(result.quote_checks, synthesis, claim_marks, reached=result.reached)
    return result.model_copy(
        update={"protocol": adopted, "drafted_criteria": drafted, "claims": claims}
    )


def skip_step(flow: ProjectFlow, checkpoint: str) -> None:
    """Skip ``checkpoint`` (a search step) through the machine, as ``auto``, with an
    ``eval.skipped`` event: upload is the eval's source. Nothing when approving
    ``gather.upload`` already skipped it, as it always does since searching was taken out (#973)."""
    machine = flow.machine
    if machine.current_checkpoint != checkpoint:
        return
    machine.start_drafting(checkpoint, by=STAND_IN)
    machine.submit(checkpoint, summary="skipped in the eval: upload is the source", by=STAND_IN)
    machine.approve(checkpoint, by=AUTO)  # the machine alone: no plan or draft to merge
    flow.store.append(
        "events",
        Event(kind=EVAL_SKIPPED, stage=checkpoint, by=STAND_IN, data={"reason": "SPEC §6"}),
    )


def _agent_only(flow: ProjectFlow) -> list[str]:
    human = latest_human_decisions(flow.store)
    return [p for p in latest_agent_decisions(flow.store) if p not in human]


def _verify_papers(flow: ProjectFlow, papers: set[str]) -> None:
    """The stand-in verifies the current agent answers of ``papers`` that no one has answered."""
    human = latest_human_answers(flow.store)
    for answer in current_answers(flow.store):
        if answer.paper_id in papers and answer.question_id not in human.get(answer.paper_id, {}):
            flow.verify(answer.paper_id, answer.question_id, by=STAND_IN)


def _measure(
    flow: ProjectFlow,
    rows: list[tuple[str, str, str, str]],
    provisional: bool,
    question: str,
    papers: int,
    *,
    reached: str,
    stopped: str | None,
    walls: dict[str, float],
    total: float,
) -> EvalResult:
    store = flow.store
    agent = latest_agent_answers(store)
    included = set(included_papers(store))
    answers = [a for p, by_q in agent.items() if p in included for a in by_q.values()]
    found = [a for a in answers if a.found]
    checks = {
        k: sum(a.quote_check == k for a in found)
        for k in ("exact", "fuzzy", "wrong_page", "not_found")
    }
    rate = (checks["exact"] + checks["fuzzy"]) / len(found) if found else None
    decisions = latest_agent_decisions(store)
    labels = {paper: decision for paper, decision, _, _ in rows}
    pairs = [(decisions[p].decision, labels[p]) for p in labels if p in decisions]
    questions = adopted_questions(store) if store.meta.protocol_version >= 1 else []
    slots = len(included) * len(questions)
    costs: dict[str, float] = {}
    for record in store.read("costs"):
        key = record.stage or "unknown"
        costs[key] = round(costs.get(key, 0.0) + record.usd, 6)
    result: dict[str, Any] = {
        "slug": store.slug,
        "question": question,
        "papers": papers,
        "labels": len(rows),
        "labels_provisional": provisional,
        "reached": reached,
        "stopped": stopped,
        "quote_check_rate": rate,
        "quote_checks": checks,
        "filter_agreement": agreement(pairs),
        "filter_kappa": cohen_kappa(pairs),
        "filter_compared": len(pairs),
        "answers_filled": (len(found) / slots) if slots else None,
        "cost_by_stage": costs,
        "total_cost_usd": round(sum(costs.values()), 6),
        "wall_seconds": walls,
        "total_wall_seconds": total,
    }
    return EvalResult.model_validate(result)


def parity_differences(
    first: EvalResult, second: EvalResult, *, noise: dict[str, float] | None = None
) -> list[str]:
    """How ``second`` differs from ``first`` beyond what two runs of one eval may: one line for
    each of :data:`PARITY_COUNTS` that is not the same, and for each rate further apart than its
    ``noise`` (default :data:`RATE_NOISE`; ``{}`` asks for every rate to be the same, as two runs
    on a scripted runtime are). A rate one run has and the other lacks is a difference, and so is
    a rate neither has: two runs that both stopped before measuring anything show no parity.
    Empty when the two runs agree."""
    allowed = RATE_NOISE if noise is None else noise
    lines = []
    for name in PARITY_COUNTS:
        a, b = getattr(first, name), getattr(second, name)
        if a != b:
            lines.append(f"{name}: {a!r} and {b!r}")
    for name in RATE_NOISE:
        a, b = getattr(first, name), getattr(second, name)
        limit = allowed.get(name, 0.0)
        if a is None and b is None:
            lines.append(f"{name}: neither run measured it")
        elif a is None or b is None or abs(a - b) > limit + 1e-9:
            lines.append(f"{name}: {a!r} and {b!r} (more than {limit} apart)")
    return lines


def write_result(result: BaseModel, target: Path) -> None:
    """Write ``result`` (an :class:`EvalResult`, or another eval's result) as JSON to ``target``
    (``eval/results/<date>.json``), outside any project.

    The one file the harness writes itself: it belongs to the repository, not to a project folder,
    so it does not go through :class:`~literate.core.store.ProjectStore`.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")


def write_report(report: dict[str, Any], target: Path) -> None:
    """Write a report of several runs (the port-parity eval's) as JSON to ``target``, outside any
    project, as :func:`write_result` does for one run."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _labelled(stop_reason: str, reason: str | None) -> str:
    """``stop_reason: reason``, without repeating a label the reason already starts with."""
    if not reason:
        return stop_reason
    return reason if reason.startswith(f"{stop_reason}:") else f"{stop_reason}: {reason}"
