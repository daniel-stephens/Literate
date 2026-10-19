"""The cost tracker: every LLM call is recorded and none may cross the budget (SPEC §3.4).

Prices are USD per million tokens, keyed by model name; the table is config that the tracker's
``prices`` argument can replace or extend. A name is resolved by the longest table entry it starts
with, so the dated names an API reports (``gpt-4o-mini-2024-07-18``) are priced as their base model
(``gpt-4o-mini``) and the pre-call estimate and the post-call record agree. A model that matches
nothing is priced at a conservative fallback so a typo over-estimates rather than under-estimates.
"""

from __future__ import annotations

import math
import os

from literate.core.models import CostRecord
from literate.core.store import ProjectStore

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
    "o3": (2.00, 8.00),
    "o4-mini": (1.10, 4.40),
}
FALLBACK_PRICE: tuple[float, float] = (15.00, 75.00)
"""Price for a model not in the table: the most expensive tier, so the budget errs on caution."""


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
        store: ProjectStore,
        budget_usd: float | None = None,
        prices: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self._store = store
        self._budget = budget_from_env() if budget_usd is None else float(budget_usd)
        if math.isnan(self._budget) or math.isinf(self._budget) or self._budget < 0:
            raise ValueError("budget must be a finite, non-negative number")
        self._prices = {**DEFAULT_PRICES, **(prices or {})}
        self._spent = sum(record.usd for record in store.read("costs"))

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

        An exact match, else the longest entry that ``model`` extends with a ``-``, ``.``, ``:``,
        ``@`` or ``/`` suffix (``gpt-4o-mini-2024-07-18`` → ``gpt-4o-mini``, not ``gpt-4o``);
        ``None`` when nothing matches.
        """
        if model in self._prices:
            return model
        candidates = [
            name
            for name in self._prices
            if model.startswith(name) and model[len(name) : len(name) + 1] in "-.:@/"
        ]
        return max(candidates, key=len) if candidates else None

    def price_of(self, model: str) -> tuple[float, float]:
        """Input and output USD per million tokens for ``model`` (fallback when unresolved)."""
        resolved = self.resolve_model(model)
        return self._prices[resolved] if resolved is not None else FALLBACK_PRICE

    def is_known_model(self, model: str) -> bool:
        """Whether ``model`` resolves to an entry in the price table."""
        return self.resolve_model(model) is not None

    def cost_of(self, model: str, tokens_in: int, tokens_out: int) -> float:
        """USD for a call with these token counts."""
        price_in, price_out = self.price_of(model)
        return (tokens_in * price_in + tokens_out * price_out) / 1_000_000

    def check(self, model: str, tokens_in: int, max_tokens_out: int) -> float:
        """Refuse a call whose estimated cost would cross the budget; return the estimate otherwise.

        Raises:
            BudgetExceededError: ``spent + estimate > budget``. Nothing is recorded.
        """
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
    ) -> CostRecord:
        """Append one call to ``costs.jsonl`` and add its cost to the running total."""
        usd = self.cost_of(model, tokens_in, tokens_out)
        record = CostRecord(
            runtime=runtime,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            usd=usd,
            stage=stage,
            prompt_hash=prompt_hash,
            protocol_version=protocol_version,
            price_source="table" if self.is_known_model(model) else "fallback",
        )
        self._store.append("costs", record)
        self._spent += usd
        return record
