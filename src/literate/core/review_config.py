"""A review's own choices: the agent runtime and model, the databases it searches, its budget.

Kept in ``config.yaml`` in the project folder, apart from ``project.yaml`` (the stage position),
so a change of model never shares a write with an approval. Each change is an event, so the audit
trail says who switched the model or turned a database off, and when. API keys never live here:
they stay in the server's environment, or encrypted in a person's model connection on the server
(H13-6a), which the config names by id.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from literate.connectors.base import (
    FACTORIES,
    Connector,
    ConnectorUnavailableError,
    connector_for,
)
from literate.core.machine import require_human
from literate.core.models import Event
from literate.core.store import CONFIG_FILE
from literate.core.store_api import Store
from literate.runtime.cost import BUDGET_ENV, budget_from_env
from literate.runtime.select import RUNTIME_NAMES

CONFIG_EVENT = "config.changed"
TURNED_OFF = "turned off for this review"


class ReviewConfigError(ValueError):
    """A config that names an unknown runtime or database, or a file that cannot be read."""


class ReviewConfig(BaseModel):
    """What ``config.yaml`` holds. ``None`` everywhere means the server's defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    runtime: str | None = None
    """One of :data:`~literate.runtime.select.RUNTIME_NAMES`; ``None`` is ``$LITERATE_RUNTIME``."""
    model: str | None = Field(default=None, max_length=100)
    """The model id for the runtime; ``None`` is the runtime's default."""
    base_url: str | None = Field(default=None, max_length=300)
    """The ``local`` runtime's OpenAI-compatible address (else ``$LITERATE_LOCAL_BASE_URL``)."""
    databases: tuple[str, ...] | None = None
    """Databases searches and lookups may use; ``None`` is every one that can run here."""
    connection: int | None = Field(default=None, ge=1)
    """The id of the owner's model connection on the server (H13-6a); when set, a run that names
    no runtime or model runs on it, and ``runtime``, ``model`` and ``base_url`` are not used."""
    budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    """The review's spending cap in USD; ``None`` is ``$LITERATE_BUDGET_USD``, which is also the
    most any review may have (:func:`review_budget`)."""

    @field_validator("runtime", "model", "base_url", mode="before")
    @classmethod
    def _blank_is_default(cls, value: object) -> object:
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("runtime")
    @classmethod
    def _known_runtime(cls, value: str | None) -> str | None:
        if value is not None and value not in RUNTIME_NAMES:
            expected = ", ".join(RUNTIME_NAMES)
            raise ValueError(f"unknown runtime {value!r}; expected one of {expected}")
        return value

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        return http_url(value)

    @field_validator("databases")
    @classmethod
    def _known_databases(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        unknown = [name for name in value if name not in FACTORIES]
        if unknown:
            raise ValueError(
                f"unknown database {', '.join(unknown)}; expected some of {', '.join(FACTORIES)}"
            )
        return tuple(name for name in FACTORIES if name in value)  # one each, in search order


def http_url(value: str | None) -> str | None:
    """``value`` without a trailing slash if it is an http(s) URL; ``None`` stays ``None``.

    Raises:
        ValueError: any other scheme, or no host.
    """
    if value is None:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"the address {value!r} is not an http(s) URL")
    return value.rstrip("/")


def load_config(store: Store) -> ReviewConfig:
    """The review's config; the defaults when it has none.

    Raises:
        ReviewConfigError: ``config.yaml`` is not valid.
        CorruptProjectError: it is not UTF-8.
    """
    text = store.read_config_text()
    if text is None:
        return ReviewConfig()
    try:
        return ReviewConfig.model_validate(yaml.safe_load(text) or {})
    except (yaml.YAMLError, ValidationError) as exc:
        raise ReviewConfigError(f"{CONFIG_FILE} cannot be read: {exc}") from exc


def review_budget(config: ReviewConfig) -> float:
    """The review's budget in USD: its own, capped by the server's ``$LITERATE_BUDGET_USD``
    (lowered after it was set, the server's value wins), else the server's.

    Raises:
        ValueError: ``$LITERATE_BUDGET_USD`` is not a non-negative number.
    """
    ceiling = budget_from_env()
    return ceiling if config.budget_usd is None else min(config.budget_usd, ceiling)


def save_config(store: Store, values: dict[str, Any], by: str) -> ReviewConfig:
    """Validate and write ``values`` as the whole config, and record who changed it.

    A changed budget may not exceed the server's ``$LITERATE_BUDGET_USD`` nor fall below what the
    review has spent; an unchanged one is not checked, so changing the model never fails on it.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        ReviewConfigError: an unknown runtime or database, or a budget out of bounds; nothing is
            written.
    """
    require_human(by, "change the review's configuration")
    try:
        config = ReviewConfig.model_validate(values)
    except ValidationError as exc:
        raise ReviewConfigError(
            "; ".join(str(error["msg"]).removeprefix("Value error, ") for error in exc.errors())
        ) from exc
    _check_budget(store, config.budget_usd)
    data = config.model_dump(mode="json")
    store.write_config_text(yaml.safe_dump(data, sort_keys=False))
    store.append("events", Event(kind=CONFIG_EVENT, by=by, data=data))
    return config


def _check_budget(store: Store, budget: float | None) -> None:
    """Refuse a new ``budget`` above the server's ceiling or below the review's spending."""
    if budget is None:
        return
    try:
        if load_config(store).budget_usd == budget:
            return
    except ReviewConfigError:
        pass  # an unreadable config.yaml is being replaced: check the budget as new
    try:
        ceiling = budget_from_env()
    except ValueError as exc:
        raise ReviewConfigError(str(exc)) from exc
    if budget > ceiling:
        raise ReviewConfigError(
            f"the budget ${budget:.2f} is above this server's ceiling of ${ceiling:.2f} "
            f"({BUDGET_ENV})"
        )
    spent = sum(record.usd for record in store.read("costs"))
    if budget < spent:
        raise ReviewConfigError(
            f"the budget ${budget:.2f} is below the ${spent:.2f} this review has already spent"
        )


def runtime_options(config: ReviewConfig, runtime: str, model: str | None) -> dict[str, Any]:
    """Constructor options a runtime needs from the review's config beyond its name.

    The ``local`` runtime takes its address and model when it is built (a local server has no
    default model); the others take the model per task.
    """
    if runtime != "local":
        return {}
    options: dict[str, Any] = {"model": model}
    if config.base_url:
        options["base_url"] = config.base_url
    return options


def resolve_agent(
    config: ReviewConfig, runtime: str | None, model: str | None
) -> tuple[str | None, str | None]:
    """The runtime and model a run uses: what the request names, else the review's config.

    A request naming another runtime than the config's does not inherit the config's model,
    which belongs to that other runtime. ``None`` leaves the server's default.
    """
    runtime = (runtime or "").strip() or None
    model = (model or "").strip() or None
    if runtime is None or runtime == config.runtime:
        return config.runtime if runtime is None else runtime, model or config.model
    return runtime, model


ConnectorProvider = Callable[[str], Connector]


def review_connectors(store: Store) -> ConnectorProvider:
    """Builds connectors from the environment, refusing the databases the review turned off.

    A refused database raises :class:`ConnectorUnavailableError`, so searches and lookups record
    it as skipped with the reason, as they do for a missing key.
    """
    chosen = load_config(store).databases

    def provider(name: str) -> Connector:
        if chosen is not None and name not in chosen:
            raise ConnectorUnavailableError(TURNED_OFF)
        return connector_for(name)

    return provider
