"""What this server can run with: runtimes, models and budget.

Read-only and secret-free: it says whether a key is set and which variable to set, never a value.
Settings that come from the environment are changed on the server, not through the API.

Route group H10-4h of ``docs/port/routes.md``: :func:`server_config`, :func:`llm_check`,
:func:`review_config`, :func:`set_review_config` and :func:`cost_estimate` (H13-5) hold the
routes' logic; ``literate_server.routes.config`` declares them. Nothing here imports a web
framework; a refusal is an :class:`~literate.api.context.InputError` (422). Only
``PUT /projects/{slug}/config`` writes, under the project's write lock; the LLM check calls the
provider, never the store. The database connectors and their check
(``POST /config/connectors/check``) were taken out in #974. A config or an LLM check holding a NUL
character is refused (422) before the lock or any call: Postgres cannot store it, and on Django it
would be refused only after the config was written, in the event that records who changed it.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import time
from collections.abc import Callable
from typing import Any, Literal

import httpx2
from pydantic import BaseModel, Field, field_validator

from literate.api.context import ApiContext, InputError, refuse_nul, require_server_models
from literate.api.projects import HumanAction
from literate.core.cost_estimate import RUNS, estimate_run
from literate.core.machine import auto_approve_enabled
from literate.core.model_check import MAX_SIZE, MIN_DECIDED
from literate.core.review_config import (
    ReviewConfigError,
    http_url,
    load_config,
    resolve_agent,
    review_budget,
    save_config,
)
from literate.core.store_api import Store
from literate.core.tasks import TASKS, task_of_run
from literate.runtime import (
    anthropic_adapter,
    claude_agent_sdk_adapter,
    codex_adapter,
    local_adapter,
    openai_adapter,
)
from literate.runtime.cost import (
    BUDGET_ENV,
    DEFAULT_PRICES,
    FALLBACK_PRICE,
    CostTracker,
    budget_from_env,
)
from literate.runtime.scripted import script_reason
from literate.runtime.select import (
    RUNTIME_ENV,
    RUNTIME_NAMES,
    runtime_name_from_env,
    server_models_enabled,
)

Which = Callable[[str], str | None]
"""Finds a program on ``PATH`` (:func:`shutil.which`); tests pass their own."""

HasModule = Callable[[str], bool]
"""Whether a Python package can be imported; tests pass their own."""


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _key_reason(variable: str) -> str | None:
    return None if (os.environ.get(variable) or "").strip() else f"{variable} is not set"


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
    model: str | None
    if name == "openai":
        model_env = openai_adapter.MODEL_ENV
        model = os.environ.get(model_env) or openai_adapter.DEFAULT_MODEL
        reason = _key_reason(openai_adapter.API_KEY_ENV)
    elif name == "anthropic":
        model_env = anthropic_adapter.MODEL_ENV
        model = os.environ.get(model_env) or anthropic_adapter.DEFAULT_MODEL
        reason = _key_reason(anthropic_adapter.API_KEY_ENV)
    elif name == "local":
        model_env = local_adapter.MODEL_ENV
        model = (os.environ.get(model_env) or "").strip() or None
        reason = None  # whether the server answers is what the LLM check finds out
    elif name == "claude_agent_sdk":
        model = claude_agent_sdk_adapter.DEFAULT_MODEL
        installed = has_module("claude_agent_sdk")
        reason = None if installed else "the claude-agent-sdk package is not installed"
    elif name == "codex":
        model = codex_adapter.DEFAULT_MODEL
        reason = None if which("codex") is not None else "the codex CLI is not on PATH"
    else:  # fake: scripted, for tests; it starts only with a script file (browser tests)
        model, reason = None, script_reason()
    return {
        "name": name,
        "default_model": model,
        "model_env": model_env,
        "ready": reason is None,
        "reason": reason,
        "models": _priced_models(name),
        **({"base_url": local_adapter.base_url_from_env()} if name == "local" else {}),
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
        server_models = server_models_enabled()
    except ValueError as exc:
        server_models = False  # an unreadable switch offers nothing: say what to fix
        problems.append(str(exc))
    if not server_models:
        default_runtime = None
    return {
        # off (#990): the server runs no model of its own, so none is offered; runs use the
        # review's model connection
        "runtimes": [_runtime(n, which, has_module) for n in RUNTIME_NAMES]
        if server_models
        else [],
        "server_models": server_models,
        "default_runtime": default_runtime,
        "runtime_env": RUNTIME_ENV,
        "budget_usd": budget,
        "budget_env": BUDGET_ENV,
        "tasks": [{"id": task, "label": label} for task, label in TASKS.items()],
        "fallback_price": {"input_usd": FALLBACK_PRICE[0], "output_usd": FALLBACK_PRICE[1]},
        "auto_approve": auto_approve_enabled(),
        # always False since searching was taken out (#973); the web still reads it until #978
        "search": False,
        # always empty since the connectors were taken out (#974); the web reads the list (it
        # refuses a config without it) until #978
        "connectors": [],
        "problems": problems,
    }


LLM_CHECK_TIMEOUT = 8.0
"""Seconds the LLM check waits for the provider to list its models."""

OPENAI_BASE_URL = "https://api.openai.com/v1"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"


def check_llm(
    runtime: str | None,
    model: str | None = None,
    base_url: str | None = None,
    transport: httpx2.BaseTransport | None = None,
) -> dict[str, Any]:
    """Whether an LLM provider answers, and which models it offers; never a key in the answer.

    ``openai``, ``anthropic`` and ``local`` are asked for their model list (``GET /models``), which
    every OpenAI-compatible server offers and which costs nothing. The CLI-driven runtimes are
    checked as ``GET /config`` checks them (installed or not). ``active`` is true when the provider
    answered; ``model_listed`` says whether the chosen model is among the models it listed.
    """
    try:
        name = (runtime or "").strip() or runtime_name_from_env()
    except ValueError as exc:
        return _llm_result(None, False, str(exc), model)
    if name not in RUNTIME_NAMES:
        return _llm_result(name, False, f"unknown runtime {name!r}", model)
    if name in ("openai", "local"):
        if name == "openai":
            url = OPENAI_BASE_URL
            key = (os.environ.get(openai_adapter.API_KEY_ENV) or "").strip()
            if not key:
                return _llm_result(name, False, f"{openai_adapter.API_KEY_ENV} is not set", model)
        else:
            default = local_adapter.base_url_from_env().rstrip("/")
            url = (base_url or "").strip().rstrip("/") or default
            # the server's local key goes only to the server's own default address, never to an
            # address typed into a request
            key = (
                (os.environ.get(local_adapter.API_KEY_ENV) or "").strip() if url == default else ""
            )
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if name == "openai":
            model = (
                model or os.environ.get(openai_adapter.MODEL_ENV) or openai_adapter.DEFAULT_MODEL
            )
        else:
            model = model or (os.environ.get(local_adapter.MODEL_ENV) or "").strip() or None
        result = _list_models(name, f"{url}/models", headers, model, transport, url)
        if name == "local" and result["active"] and model:
            result["tools"] = _ollama_tools(url, model, transport)
        return result
    if name == "anthropic":
        key = (os.environ.get(anthropic_adapter.API_KEY_ENV) or "").strip()
        if not key:
            return _llm_result(name, False, f"{anthropic_adapter.API_KEY_ENV} is not set", model)
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        model = (
            model or os.environ.get(anthropic_adapter.MODEL_ENV) or anthropic_adapter.DEFAULT_MODEL
        )
        return _list_models(name, ANTHROPIC_MODELS_URL, headers, model, transport, None)
    info = _runtime(name, shutil.which, _has_module)  # CLI runtimes and fake: no endpoint to ask
    return _llm_result(name, bool(info["ready"]), info["reason"], model or info["default_model"])


def check_with_key(
    kind: str,
    model: str,
    base_url: str | None,
    key: str | None,
    transport: httpx2.BaseTransport | None = None,
    *,
    tools: bool = True,
    chat_only: bool = False,
) -> dict[str, Any]:
    """Whether a person's own model connection answers with its own key (#1043).

    Like :func:`check_llm`, it asks the provider for its model list (which costs nothing) and
    never uses a key of the server's: ``kind`` is ``openai``, ``anthropic`` or
    ``openai-compatible`` (at ``base_url``, the caller having checked the address). The answer never
    holds the key.
    """
    if kind == "anthropic":
        headers = {"x-api-key": key or "", "anthropic-version": "2023-06-01"}
        # the list is paged (20 a page by default): ask for the largest page (#1044 R1-1)
        url = f"{ANTHROPIC_MODELS_URL}?limit=1000"
        return _list_models("anthropic", url, headers, model, transport, None)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if kind == "openai":
        keep = _chats if chat_only else None  # filtered before the list is cut (#1055 R1-5)
        return _list_models(
            "openai", f"{OPENAI_BASE_URL}/models", headers, model, transport, None, keep
        )
    url = (base_url or "").rstrip("/")
    result = _list_models("local", f"{url}/models", headers, model, transport, url)
    if result["active"] and tools:
        result["tools"] = _ollama_tools(url, model, transport)
    return result


NOT_CHAT = (
    "embedding",
    "tts",
    "whisper",
    "dall-e",
    "moderation",
    "audio",
    "realtime",
    "transcribe",
    "image",
    "search",
    "babbage",
    "davinci",
    "computer-use",
    "sora",
    "instruct",
)
"""Parts of an OpenAI model name that mark a model no Literate agent can chat with (#1054)."""


def list_models_with_key(
    kind: str,
    base_url: str | None,
    key: str | None,
    transport: httpx2.BaseTransport | None = None,
) -> dict[str, Any]:
    """The models a person's key can use, for the connection form's dropdown (#1054).

    ``{"active", "reason", "models"}``: like :func:`check_with_key`, it asks the provider for its
    model list (no tokens are spent) and never answers the key. OpenAI's list leaves out models
    that cannot chat (:data:`NOT_CHAT`); other providers' lists are as they come. At most 200.
    """
    answer = check_with_key(kind, "", base_url, key, transport, tools=False, chat_only=True)
    models = [str(m) for m in answer.get("models") or []]
    return {"active": bool(answer["active"]), "reason": answer.get("reason"), "models": models}


def _chats(model: str) -> bool:
    return not any(part in model.lower() for part in NOT_CHAT)


def _ollama_tools(url: str, model: str, transport: httpx2.BaseTransport | None) -> bool | None:
    """Whether an Ollama model can call tools, which every Literate agent needs.

    Ollama says so in ``/api/show`` (``capabilities``); another server, or a model Ollama does not
    know, gives ``None`` (unknown) and the first run finds out.
    """
    if not url.endswith("/v1"):
        return None
    try:
        with httpx2.Client(timeout=LLM_CHECK_TIMEOUT, transport=transport) as client:
            response = client.post(f"{url[: -len('/v1')]}/api/show", json={"model": model})
        capabilities = response.json().get("capabilities") if response.status_code == 200 else None
    except (httpx2.HTTPError, ValueError, AttributeError):
        return None
    return "tools" in capabilities if isinstance(capabilities, list) else None


def _list_models(
    name: str,
    url: str,
    headers: dict[str, str],
    model: str | None,
    transport: httpx2.BaseTransport | None,
    base_url: str | None,
    keep: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        with httpx2.Client(timeout=LLM_CHECK_TIMEOUT, transport=transport) as client:
            response = client.get(url, headers=headers)
    except httpx2.HTTPError as exc:
        reason = f"cannot reach {url}: {type(exc).__name__}"
        return _llm_result(name, False, reason, model, base_url=base_url, started=started)
    except UnicodeEncodeError:  # a key pasted with a curly quote or a dash (#1044 R1-3)
        reason = "the key contains a character that cannot be sent: type or paste it again"
        return _llm_result(name, False, reason, model, base_url=base_url, started=started)
    if response.status_code in (401, 403):
        reason = f"the provider refused the key (HTTP {response.status_code})"
        return _llm_result(name, False, reason, model, base_url=base_url, started=started)
    if response.status_code != 200:
        reason = f"{url} answered HTTP {response.status_code}"
        return _llm_result(name, False, reason, model, base_url=base_url, started=started)
    try:
        listed = [str(item["id"]) for item in response.json().get("data", []) if "id" in item]
    except (ValueError, AttributeError, TypeError, KeyError):
        reason = f"{url} did not answer with a model list"
        return _llm_result(name, False, reason, model, base_url=base_url, started=started)
    answer = _llm_result(name, True, None, model, models=listed, base_url=base_url, started=started)
    # whether the model is listed is read from the whole list; only the list answered is cut
    # (#1044 R1-1: a gateway such as OpenRouter lists far more than 200)
    answer["models"] = sorted(m for m in listed if keep is None or keep(m))[:200]
    return answer


def _llm_result(
    runtime: str | None,
    active: bool,
    reason: str | None,
    model: str | None,
    *,
    models: list[str] | None = None,
    base_url: str | None = None,
    started: float | None = None,
) -> dict[str, Any]:
    # Ollama lists "llama3.1:latest" and runs "llama3.1" as the same model
    listed = (
        None
        if models is None or not model
        else model in models or (":" not in model and f"{model}:latest" in models)
    )
    ms = 0 if started is None else round((time.monotonic() - started) * 1000)
    return {
        "runtime": runtime,
        "active": active,
        "reason": reason,
        "model": model,
        "model_listed": listed,
        "models": models or [],
        "base_url": base_url,
        "ms": ms,
        "tools": None,
    }


# ---- the routes (H10-4h) ---------------------------------------------------------------------


class ConfigIn(HumanAction):
    """Body of ``PUT /projects/{slug}/config``: the whole config; ``null`` is the default."""

    runtime: str | None = None
    model: str | None = Field(default=None, max_length=100)
    base_url: str | None = Field(default=None, max_length=300)
    databases: list[str] | None = Field(default=None, max_length=20)
    """Read and ignored since the connectors were taken out (#974); the web still sends it until
    #978."""
    connection: int | None = None
    tasks: dict[str, int] | None = None
    """Each task's own model connection (#1057); ``null`` (or left out) keeps the stored ones, so
    a page that does not know about tasks never clears them. ``{}`` clears them all."""
    budget_usd: float | None = None


class LlmCheckIn(BaseModel):
    """Body of ``POST /config/llm/check``: what to check; empty is the server default."""

    runtime: str | None = None
    model: str | None = Field(default=None, max_length=100)
    base_url: str | None = Field(default=None, max_length=300)

    @field_validator("base_url", mode="before")
    @classmethod
    def _http_url(cls, value: object) -> object:
        if isinstance(value, str):
            return http_url(value.strip() or None)
        return value


def llm_check(body: LlmCheckIn) -> dict[str, Any]:
    """``POST /config/llm/check``: ask an LLM provider for its models (is the connection active,
    is the model there). Blocking: an async server runs it off its event loop."""
    refuse_nul(body)
    require_server_models()  # it asks with the server's own keys (#990)
    return check_llm(body.runtime, body.model, body.base_url)


def review_config(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /projects/{slug}/config``: the review's runtime, model, connection and budget
    (``None`` is the server's default); ``databases`` is always ``None`` since #974."""
    try:
        return load_config(ctx.store(slug)).model_dump(mode="json")
    except ReviewConfigError as exc:
        raise InputError(str(exc)) from exc


def set_review_config(ctx: ApiContext, slug: str, body: ConfigIn) -> dict[str, Any]:
    """``PUT /projects/{slug}/config``: replace the review's runtime, model, connection and
    budget, recorded as an event, under the project's write lock; ``databases`` is ignored."""
    refuse_nul(body)
    values = body.model_dump(exclude={"by"})
    with ctx.writing(slug):
        try:
            if body.tasks is None:  # kept as stored (#1057); an unreadable config has none
                try:
                    values["tasks"] = load_config(ctx.store(slug)).tasks
                except ReviewConfigError:
                    values["tasks"] = {}
            saved = save_config(ctx.store(slug), values, by=body.by)
        except ReviewConfigError as exc:
            raise InputError(str(exc)) from exc
    return saved.model_dump(mode="json")


def cost_estimate(ctx: ApiContext, slug: str, run: str, size: int | None = None) -> dict[str, Any]:
    """``GET /projects/{slug}/cost-estimate?run=…``: what the agent run ``run`` would cost on the
    review's model and on every other priced model, the budget, what is spent and left, and
    whether the high end fits (:func:`literate.core.cost_estimate.estimate_run`). Reads only.
    ``&size=…`` prices a run of that size, for a run that takes one (a model check, H13-6b).

    Raises:
        InputError: ``run`` is not one of :data:`~literate.core.cost_estimate.RUNS`, ``size``
            is given for a run that takes none or is out of range, or the review's config or
            the server's budget cannot be read (422).
    """
    if run not in RUNS:
        raise InputError(f"no agent run {run!r}; expected one of {', '.join(RUNS)}")
    if size is not None:
        if RUNS[run].sized is None:
            raise InputError(f"the agent run {run!r} does not take a size")
        if not MIN_DECIDED <= size <= MAX_SIZE:
            raise InputError(f"a model check takes {MIN_DECIDED} to {MAX_SIZE} papers, not {size}")
    store = ctx.store(slug)
    try:
        config = load_config(store)
        task = task_of_run(run)
        # the run's task's own connection, else the review's (#1057)
        connection = (config.tasks.get(task) if task else None) or config.connection
        if connection is not None and ctx.connection_for is not None:
            return _connection_estimate(ctx, store, run, connection, review_budget(config), size)
        require_server_models()  # no estimate on a server model that would refuse the run (#990)
        name, model = resolve_agent(config, None, None)
        name = name or runtime_name_from_env()
        tracker = CostTracker(store, budget_usd=review_budget(config))
    except ValueError as exc:  # ReviewConfigError, a bad LITERATE_RUNTIME or budget
        raise InputError(str(exc)) from exc
    if model is None:
        model = _runtime(name, shutil.which, _has_module)["default_model"]
    estimate = estimate_run(
        store, run, tracker, runtime=name, model=model, free=name == "local", size=size
    )
    return estimate.model_dump(mode="json")


def _connection_estimate(
    ctx: ApiContext, store: Store, run: str, connection: int, budget: float, size: int | None
) -> dict[str, Any]:
    """The estimate on the review's model connection, with its prices; its key is not read."""
    assert ctx.connection_for is not None
    found = ctx.connection_for(store, connection, False)
    tracker = CostTracker(store, budget_usd=budget, prices=found.prices())
    source: Literal["connection", "unpriced"] = "connection" if found.priced else "unpriced"
    estimate = estimate_run(
        store,
        run,
        tracker,
        runtime=found.runtime,
        model=found.model,
        free=found.free,
        connection=None if found.free else source,
        size=size,
    )
    return estimate.model_dump(mode="json")
