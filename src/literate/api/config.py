"""What this server can run with: runtimes, models, budget and database connectors.

Read-only and secret-free: it says whether a key is set and which variable to set, never a value.
Settings that come from the environment are changed on the server, not through the API.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx2

from literate.connectors.base import (
    FACTORIES,
    ConnectorError,
    ConnectorUnavailableError,
    available_connectors,
)
from literate.core.machine import auto_approve_enabled
from literate.runtime import (
    anthropic_adapter,
    claude_agent_sdk_adapter,
    codex_adapter,
    openai_adapter,
)
from literate.runtime.cost import BUDGET_ENV, DEFAULT_PRICES, FALLBACK_PRICE, budget_from_env
from literate.runtime.select import RUNTIME_ENV, RUNTIME_NAMES, runtime_name_from_env

Which = Callable[[str], str | None]
"""Finds a program on ``PATH`` (:func:`shutil.which`); tests pass their own."""

HasModule = Callable[[str], bool]
"""Whether a Python package can be imported; tests pass their own."""


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _key_reason(variable: str) -> str | None:
    return None if (os.environ.get(variable) or "").strip() else f"{variable} is not set"


CHECK_TIMEOUT = 20.0
"""Seconds the whole connection check may take; slower databases are reported as failed."""

CHECK_QUERY = "systematic review"
"""What the connection check searches for: common enough that every database has hits."""


def _priced_models(name: str) -> list[dict[str, Any]]:
    """The models of runtime ``name`` the cost tracker has prices for (USD per 1M tokens)."""
    if name == "openai":
        ids = [m for m in DEFAULT_PRICES if not m.startswith(("claude-", "fake-"))]
    elif name == "anthropic":
        ids = [m for m in DEFAULT_PRICES if m.startswith("claude-")]
    else:
        return []
    return [
        {"id": m, "input_usd": DEFAULT_PRICES[m][0], "output_usd": DEFAULT_PRICES[m][1]}
        for m in ids
    ]


def _runtime(name: str, which: Which, has_module: HasModule) -> dict[str, Any]:
    """One runtime: its default model, the variable that sets it, and why it cannot start."""
    model_env: str | None = None
    if name == "openai":
        model_env = openai_adapter.MODEL_ENV
        model = os.environ.get(model_env) or openai_adapter.DEFAULT_MODEL
        reason = _key_reason(openai_adapter.API_KEY_ENV)
    elif name == "anthropic":
        model_env = anthropic_adapter.MODEL_ENV
        model = os.environ.get(model_env) or anthropic_adapter.DEFAULT_MODEL
        reason = _key_reason(anthropic_adapter.API_KEY_ENV)
    elif name == "claude_agent_sdk":
        model = claude_agent_sdk_adapter.DEFAULT_MODEL
        installed = has_module("claude_agent_sdk")
        reason = None if installed else "the claude-agent-sdk package is not installed"
    elif name == "codex":
        model = codex_adapter.DEFAULT_MODEL
        reason = None if which("codex") is not None else "the codex CLI is not on PATH"
    else:  # fake: scripted, for tests
        model, reason = None, None
    return {
        "name": name,
        "default_model": model,
        "model_env": model_env,
        "ready": reason is None,
        "reason": reason,
        "models": _priced_models(name),
    }


def server_config(
    which: Which = shutil.which, has_module: HasModule = _has_module
) -> dict[str, Any]:
    """The facts behind ``GET /config``, read from the server's environment.

    A setting the environment gets wrong (an unknown ``LITERATE_RUNTIME``, a bad budget) is
    reported in ``problems`` rather than raised, so the page can say what to fix.
    """
    problems: list[str] = []
    try:
        default_runtime: str | None = runtime_name_from_env()
    except ValueError as exc:
        default_runtime = None
        problems.append(str(exc))
    try:
        budget: float | None = budget_from_env()
    except ValueError as exc:
        budget = None
        problems.append(str(exc))

    try:
        ready, skipped = available_connectors()
    except Exception as exc:  # a broken connector factory: say so, never a 500 for the page
        ready, skipped = {}, {name: "could not be checked" for name in FACTORIES}
        problems.append(f"the databases could not be checked: {type(exc).__name__}: {exc}")
    for connector in ready.values():
        connector.close()  # only asked whether they could run

    return {
        "runtimes": [_runtime(name, which, has_module) for name in RUNTIME_NAMES],
        "default_runtime": default_runtime,
        "runtime_env": RUNTIME_ENV,
        "budget_usd": budget,
        "budget_env": BUDGET_ENV,
        "fallback_price": {"input_usd": FALLBACK_PRICE[0], "output_usd": FALLBACK_PRICE[1]},
        "auto_approve": auto_approve_enabled(),
        "connectors": [
            {"name": name, "ready": name in ready, "reason": skipped.get(name)}
            for name in FACTORIES
        ],
        "problems": problems,
    }


def check_connector(
    name: str,
    env: Mapping[str, str] | None = None,
    transport: httpx2.BaseTransport | None = None,
) -> dict[str, Any]:
    """Search database ``name`` for one record and report how it went.

    ``status`` is ``ok`` (with the database's total hits), ``skipped`` (it cannot run here, for
    example its key is not set) or ``failed`` (it was called and did not answer properly).
    """
    started = time.monotonic()
    status: str
    reason: str | None
    total: int | None
    try:
        factory = FACTORIES[name]
        connector = factory(os.environ if env is None else env, transport)
    except ConnectorUnavailableError as exc:
        return {"name": name, "status": "skipped", "reason": str(exc), "total": None, "ms": 0}
    except Exception as exc:  # a broken factory: this database failed, the others still report
        reason = f"unexpected {type(exc).__name__}: {exc}"
        return {"name": name, "status": "failed", "reason": reason, "total": None, "ms": 0}
    try:
        with connector:
            page = connector.search_page(CHECK_QUERY, limit=1)
    except ConnectorError as exc:
        status, reason, total = "failed", str(exc), None
    except Exception as exc:  # reported, not raised: one broken database must not hide the rest
        status, reason, total = "failed", f"unexpected {type(exc).__name__}: {exc}", None
    else:
        status, reason, total = "ok", None, page.total
    ms = round((time.monotonic() - started) * 1000)
    return {"name": name, "status": status, "reason": reason, "total": total, "ms": ms}


def check_all(
    env: Mapping[str, str] | None = None,
    transport: httpx2.BaseTransport | None = None,
    timeout: float = CHECK_TIMEOUT,
) -> list[dict[str, Any]]:
    """:func:`check_connector` for every database, in parallel, in search order.

    The whole check answers within ``timeout`` seconds: a database still retrying then (a rate
    limit with a long ``Retry-After``) is reported as failed, and its thread finishes on its own,
    bounded by the connector's own timeout and retries (about 70 s at most); a person clicking the
    check again meanwhile starts a new set of threads.
    """
    pool = ThreadPoolExecutor(max_workers=len(FACTORIES))
    futures = {name: pool.submit(check_connector, name, env, transport) for name in FACTORIES}
    deadline = time.monotonic() + timeout
    results: list[dict[str, Any]] = []
    for name, future in futures.items():
        try:
            results.append(future.result(timeout=max(0.0, deadline - time.monotonic())))
        except TimeoutError:
            reason = f"no answer within {timeout:g} s"
            ms = round(timeout * 1000)
            results.append(
                {"name": name, "status": "failed", "reason": reason, "total": None, "ms": ms}
            )
    pool.shutdown(wait=False, cancel_futures=True)
    return results
