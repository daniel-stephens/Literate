"""The cost tracker: every LLM call is recorded and none may cross the budget (SPEC §3.4).

Prices are USD per million tokens, keyed by model name; the table is config that the tracker's
``prices`` argument can replace or extend. A dated snapshot name an API reports
(``gpt-4o-mini-2024-07-18``, or Anthropic's compact ``claude-haiku-4-5-20251001``) is priced as
its base entry (``gpt-4o-mini``, ``claude-haiku-4-5``), so the pre-call estimate and the post-call
record agree; nothing else is inferred, because variants such as ``gpt-5-pro`` or ``o3-pro`` cost
many times their base. A model not in the table is priced at a conservative fallback
so a typo or an unlisted variant over-estimates rather than under-estimates.

Near the limit (H13-5): when a recorded call takes spending to 80% and then 95% of the budget, the
tracker appends one ``budget.warning`` event for each to the project's events, so the run's live
stream shows it. Each threshold warns once per budget value, read back from the events, so a
second process or a later run on the same budget does not warn again; a changed budget may.
"""

from __future__ import annotations

import math
import os
import re

from literate.core.models import CostRecord, Event
from literate.core.store_api import Store

BUDGET_ENV = "LITERATE_BUDGET_USD"
DEFAULT_BUDGET_USD = 25.0

# (input USD per 1M tokens, output USD per 1M tokens). Model names are config, not code.
DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "fake-1": (0.0, 0.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5-nano": (0.05, 0.40),
    "gpt-5-pro": (15.00, 120.00),
    "o3": (2.00, 8.00),
    "o3-pro": (20.00, 80.00),
    "o3-deep-research": (10.00, 40.00),
    "o4-mini": (1.10, 4.40),
    "o4-mini-deep-research": (2.00, 8.00),
    # Claude API list rates checked 2026-10-19 at
    # https://platform.claude.com/docs/en/about-claude/pricing (USD per 1M tokens).
    # Aliases only; a trailing YYYYMMDD snapshot resolves to the alias.
    # claude-haiku-5-5's short-prompt rate is $0.10/$0.50; this row is the over-100k tier
    # ($0.50/$2.50) so a long prompt is never under-charged. claude-opus-5-5 ($4/$20) is the
    # published rate, below claude-opus-5 ($5/$25).
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-haiku-5-5": (0.50, 2.50),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-5-5": (4.00, 20.00),
}
_SNAPSHOT = re.compile(r"^(?P<base>.+?)-\d{4}-\d{2}-\d{2}$")
_COMPACT_SNAPSHOT = re.compile(r"^(?P<base>.+?)-\d{8}$")
FALLBACK_PRICE: tuple[float, float] = (20.00, 120.00)
"""Price for a model not in the table: the most expensive tier, so the budget errs on caution."""

BUDGET_WARNING = "budget.warning"
"""The event a call that takes spending past a :data:`WARN_AT` share of the budget leaves."""
WARN_AT: tuple[float, ...] = (0.80, 0.95)
"""Shares of the budget at which a run warns, once each (H13-5)."""
WARNING_ACTOR = "literate-cost"


class BudgetExceededError(Exception):
    """The estimated cost of a call would take spending past the budget."""

    def __init__(self, estimated_usd: float, spent_usd: float, budget_usd: float) -> None:
        self.estimated_usd = estimated_usd
        self.spent_usd = spent_usd
        self.budget_usd = budget_usd
        super().__init__(
            f"call estimated at ${estimated_usd:.4f} would take spending from ${spent_usd:.4f} "
            f"past the budget of ${budget_usd:.2f}"
        )


def budget_from_env() -> float:
    """The budget in USD from ``LITERATE_BUDGET_USD`` (default 25): a non-negative number."""
    raw = os.environ.get(BUDGET_ENV)
    if raw is None or raw.strip() == "":
        return DEFAULT_BUDGET_USD
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{BUDGET_ENV}={raw!r} is not a number") from exc
    if math.isnan(value) or math.isinf(value) or value < 0:
        raise ValueError(f"{BUDGET_ENV}={raw!r} must be a finite, non-negative number")
    return value


class CostTracker:
    """Records LLM calls to a project's ``costs.jsonl`` and enforces the budget.

    Spending already in the log counts, so a restarted process keeps the same running total.
    """

    def __init__(
        self,
        store: Store,
        budget_usd: float | None = None,
        prices: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self._store = store
        self._budget = budget_from_env() if budget_usd is None else float(budget_usd)
        if math.isnan(self._budget) or math.isinf(self._budget) or self._budget < 0:
            raise ValueError("budget must be a finite, non-negative number")
        self._prices = {**DEFAULT_PRICES, **(prices or {})}
        self._free_runtimes: set[str] = set()
        self._spent = sum(record.usd for record in store.read("costs"))
        self._warned: set[float] = set()

    @property
    def budget_usd(self) -> float:
        """The cap in USD."""
        return self._budget

    @property
    def spent_usd(self) -> float:
        """USD spent so far, including calls recorded before this process started."""
        return self._spent

    def remaining(self) -> float:
        """USD left before the budget is reached (never negative)."""
        return max(0.0, self._budget - self._spent)

    def resolve_model(self, model: str) -> str | None:
        """The price-table entry for ``model``.

        An exact match, else the entry left after stripping one trailing snapshot date
        (``gpt-4o-mini-2024-07-18`` → ``gpt-4o-mini``, or ``claude-haiku-4-5-20251001`` →
        ``claude-haiku-4-5``); ``None`` otherwise. No other inference: ``gpt-5-pro`` is not
        ``gpt-5`` and an unlisted variant falls back to the conservative rate.
        """
        if model in self._prices:
            return model
        for pattern in (_SNAPSHOT, _COMPACT_SNAPSHOT):
            match = pattern.match(model)
            if match and match.group("base") in self._prices:
                return match.group("base")
        return None

    def price_of(self, model: str) -> tuple[float, float]:
        """Input and output USD per million tokens for ``model`` (fallback when unresolved)."""
        resolved = self.resolve_model(model)
        return self._prices[resolved] if resolved is not None else FALLBACK_PRICE

    def charge_nothing_for(self, runtime: str) -> None:
        """Calls by ``runtime`` cost nothing from now on: it runs on the person's own machine.

        Keyed on the runtime, not the model name, so a cloud call with the same model id is still
        priced; the record is zero whatever model name the server reports back.
        """
        self._free_runtimes.add(runtime)

    def is_known_model(self, model: str) -> bool:
        """Whether ``model`` resolves to an entry in the price table."""
        return self.resolve_model(model) is not None

    def cost_of(self, model: str, tokens_in: int, tokens_out: int) -> float:
        """USD for a call with these token counts."""
        price_in, price_out = self.price_of(model)
        return (tokens_in * price_in + tokens_out * price_out) / 1_000_000

    def check(
        self, model: str, tokens_in: int, max_tokens_out: int, runtime: str | None = None
    ) -> float:
        """Refuse a call whose estimated cost would cross the budget; return the estimate otherwise.

        Raises:
            BudgetExceededError: ``spent + estimate > budget``. Nothing is recorded.
        """
        if runtime in self._free_runtimes:
            return 0.0
        estimate = self.cost_of(model, tokens_in, max_tokens_out)
        if self._spent + estimate > self._budget:
            raise BudgetExceededError(estimate, self._spent, self._budget)
        return estimate

    def record(
        self,
        *,
        runtime: str,
        model: str,
        tokens_in: int,
        tokens_out: int,
        stage: str | None,
        prompt_hash: str,
        protocol_version: int = 0,
        reported_usd: float | None = None,
        requested_model: str | None = None,
    ) -> CostRecord:
        """Append one call to ``costs.jsonl`` and add its cost to the running total.

        ``model`` is the model that answered; ``requested_model`` the name that was asked for,
        from a runtime whose provider says which model it ran (H13-12).

        ``reported_usd`` is the provider's own figure when it gives one (an agent SDK reporting a
        whole run); the larger of it and the price table's is charged, so the budget never
        under-counts.
        """
        usd = 0.0 if runtime in self._free_runtimes else self.cost_of(model, tokens_in, tokens_out)
        if reported_usd is not None:
            usd = max(usd, reported_usd)
        record = CostRecord(
            runtime=runtime,
            model=model,
            requested_model=requested_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            usd=usd,
            stage=stage,
            prompt_hash=prompt_hash,
            protocol_version=protocol_version,
            price_source=(
                "free"
                if runtime in self._free_runtimes
                else "table"
                if self.is_known_model(model)
                else "fallback"
            ),
        )
        self._store.append("costs", record)
        self._spent += usd
        self._warn(stage)
        return record

    def _warn(self, stage: str | None) -> None:
        """Append a ``budget.warning`` for each :data:`WARN_AT` share the spending has reached
        and no event has warned of yet at this budget (none for a budget of 0)."""
        if self._budget <= 0:
            return
        due = [t for t in WARN_AT if t not in self._warned and self._spent >= t * self._budget]
        if not due:
            return
        # Reading and appending are not one step: two processes crossing the same threshold at the
        # same moment could both warn. Rare (one job runs on a project at a time) and harmless.
        recorded = {  # another tracker on the project (a worker, an earlier run) may have warned
            float(event.data.get("threshold", -1))
            for event in self._store.read("events")
            if event.kind == BUDGET_WARNING and event.data.get("budget_usd") == self._budget
        }
        for threshold in due:
            self._warned.add(threshold)
            if threshold in recorded:
                continue
            percent = round(threshold * 100)
            self._store.append(
                "events",
                Event(
                    kind=BUDGET_WARNING,
                    stage=stage,
                    by=WARNING_ACTOR,
                    data={
                        "threshold": threshold,
                        "budget_usd": self._budget,
                        "spent_usd": round(self._spent, 6),
                        "message": (
                            f"{percent}% of the budget is spent: ${self._spent:.2f} of "
                            f"${self._budget:.2f}"
                        ),
                    },
                ),
            )
