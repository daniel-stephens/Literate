"""Check a new model against the papers the person has already decided (H13-6b, SPEC §7 H13-6).

Before a review switches to another model (a person's own connection, or another runtime and
model), the person can see how far that model agrees with their own title/abstract decisions,
measured as the blind check measures the agent (H3-6): agreement and Cohen's kappa. This module
holds what the check reads and records; :mod:`literate.stages.model_check` runs it.

The sample is papers the person decided ``include`` or ``exclude`` at ``filter`` (an ``unsure`` is
not a decision to agree with), :data:`DEFAULT_SIZE` by default and at most :data:`MAX_SIZE`, half
of each where there are enough, in a seeded order: the same seed and decisions give the same
papers, so two models checked with one seed are compared on the same papers. A check records
one ``model.checked`` event and nothing else: no decision, no transition.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.calibration import seeded_order
from literate.core.decisions import FILTER, latest_human_decisions
from literate.core.models import DecisionValue
from literate.core.store_api import Store

CHECKPOINT = FILTER
"""The check's runs and its event are recorded under ``filter``."""
MODEL_CHECK_AGENT = "model-check-agent"
"""The ``by`` of the check's ``agent.run`` events: the filter agent's history (H13-5) stays the
filter agent's own, not mixed with another model's runs."""
MODEL_CHECKED = "model.checked"
DEFAULT_SIZE = 20
MAX_SIZE = 50
MIN_DECIDED = 10
"""Fewer decided papers than this give no check: a kappa on a handful says nothing."""
SHOWN = 10
"""Checks the results route answers, newest first."""


class ModelCheckError(ValueError):
    """A check that cannot run (too few decided papers, no adopted protocol): nothing is written."""


class Disagreement(BaseModel):
    """A paper on which the model and the person decided differently."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    title: str
    person: DecisionValue
    model: DecisionValue
    reason: str
    """The model's reason."""


class ModelCheck(BaseModel):
    """One check of a model against the person's decisions, as its event records it."""

    model_config = ConfigDict(frozen=True)

    model: str | None
    runtime: str
    connection: int | None = None
    """The model connection checked (H13-6a), ``None`` for the server's runtimes."""
    connection_name: str | None = None
    connection_host: str | None = None
    """The host the connection sent the papers to, kept so the data-use page can name it after the
    connection is deleted (H13-6c)."""
    by: str
    """Who started it."""
    seed: int
    size: int
    papers: tuple[str, ...]
    """The papers screened, in order: the sample, less any a budget stop left out. A paper the
    model could not judge is here (its runs were paid for) and in ``not_judged``."""
    n: int
    """Papers the model judged (the pairs agreement and kappa are over)."""
    agreement: float | None
    kappa: float | None
    disagreements: tuple[Disagreement, ...] = ()
    not_judged: tuple[str, ...] = ()
    """Papers the model gave no verdict on, after a retry."""
    stopped: str | None = None
    """``budget`` when the budget ended it before every paper, else ``None``."""
    cost_usd: float = 0.0
    protocol_version: int
    guide_version: int | None = None
    time: str | None = None
    """When it was recorded (read back from the event)."""


def decided_papers(store: Store) -> dict[str, DecisionValue]:
    """Library papers the person decided ``include`` or ``exclude`` at ``filter``, in library
    order, with that decision."""
    human = latest_human_decisions(store, FILTER)
    return {
        p: human[p].decision
        for p in store.list_papers()
        if p in human and human[p].decision in ("include", "exclude")
    }


def check_size(store: Store, size: int = DEFAULT_SIZE) -> int:
    """Papers a check of ``size`` would screen now (the cost estimate's count): ``0`` when the
    person has decided fewer than :data:`MIN_DECIDED` papers, since the check is refused."""
    decided = len(decided_papers(store))
    return 0 if decided < MIN_DECIDED else min(size, decided)


def model_sample(store: Store, size: int = DEFAULT_SIZE, seed: int = 0) -> list[str]:
    """The papers a check with ``seed`` screens: up to ``size`` decided papers, half included and
    half excluded where there are enough (the rest from the other side), in a seeded order.

    Raises:
        ModelCheckError: ``size`` is outside 1 to :data:`MAX_SIZE`, or the person has decided
            fewer than :data:`MIN_DECIDED` papers.
    """
    if not 1 <= size <= MAX_SIZE:
        raise ModelCheckError(f"a model check takes 1 to {MAX_SIZE} papers, not {size}")
    decided = decided_papers(store)
    if len(decided) < MIN_DECIDED:
        raise ModelCheckError(
            f"a model check needs at least {MIN_DECIDED} papers you have included or excluded at"
            f" title/abstract; you have decided {len(decided)}"
        )
    base = f"{store.slug}:model-check-{seed}"
    included = seeded_order(f"{base}:include", [p for p, d in decided.items() if d == "include"])
    excluded = seeded_order(f"{base}:exclude", [p for p, d in decided.items() if d == "exclude"])
    n_in = min(len(included), size // 2)
    n_ex = min(len(excluded), size - n_in)
    n_in = min(len(included), size - n_ex)
    return seeded_order(base, included[:n_in] + excluded[:n_ex])


def model_checks(store: Store, limit: int = SHOWN) -> list[ModelCheck]:
    """The latest ``limit`` checks, newest first."""
    found: list[ModelCheck] = []
    for event in reversed(store.read("events")):
        if event.kind == MODEL_CHECKED:
            data: dict[str, Any] = {**event.data, "time": event.time.isoformat()}
            found.append(ModelCheck.model_validate(data))
            if len(found) == limit:
                break
    return found


def checked_papers(store: Store) -> int:
    """Papers screened by checks so far, judged or not (the estimate's history: every paper's
    runs were paid for, so tokens are divided by all of them)."""
    events = store.read("events")
    return sum(len(e.data.get("papers") or []) for e in events if e.kind == MODEL_CHECKED)
