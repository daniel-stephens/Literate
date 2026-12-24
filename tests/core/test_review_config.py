"""A review's runtime, model, databases and budget: config.yaml, its events, how runs read it."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.connectors.base import ConnectorUnavailableError
from literate.core.machine import ApprovalError
from literate.core.models import CostRecord
from literate.core.review_config import (
    CONFIG_EVENT,
    TURNED_OFF,
    ReviewConfig,
    ReviewConfigError,
    load_config,
    resolve_agent,
    review_budget,
    review_connectors,
    runtime_options,
    save_config,
)
from literate.core.store import ProjectStore
from literate.stages.search import database_availability


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", name="Demo", review_type="scoping")


def test_no_file_is_the_server_default(store: ProjectStore) -> None:
    assert load_config(store) == ReviewConfig(runtime=None, model=None, databases=None)


def test_save_writes_the_file_and_an_event(store: ProjectStore) -> None:
    saved = save_config(
        store,
        {"runtime": "openai", "model": " gpt-4.1 ", "databases": ["openalex", "arxiv", "arxiv"]},
        by="dana",
    )
    assert saved == ReviewConfig(runtime="openai", model="gpt-4.1", databases=("arxiv", "openalex"))
    assert load_config(ProjectStore.open(store.path.parent, "demo")) == saved
    event = store.read("events")[-1]
    assert event.kind == CONFIG_EVENT and event.by == "dana"
    assert event.data == {
        "runtime": "openai",
        "model": "gpt-4.1",
        "base_url": None,
        "databases": ["arxiv", "openalex"],
        "connection": None,
        "budget_usd": None,
    }


def test_blank_values_are_the_default(store: ProjectStore) -> None:
    assert save_config(store, {"runtime": " ", "model": ""}, by="dana") == ReviewConfig()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"runtime": "gpt"}, "unknown runtime 'gpt'"),
        ({"databases": ["arxiv", "jstor"]}, "unknown database jstor"),
        ({"temperature": 0}, "Extra inputs"),
    ],
)
def test_bad_values_write_nothing(
    store: ProjectStore, values: dict[str, object], message: str
) -> None:
    events = len(store.read("events"))
    with pytest.raises(ReviewConfigError, match=message):
        save_config(store, values, by="dana")
    assert store.read_config_text() is None and len(store.read("events")) == events


def test_only_a_person_changes_it(store: ProjectStore) -> None:
    with pytest.raises(ApprovalError):
        save_config(store, {"runtime": "openai"}, by="agent")
    assert store.read_config_text() is None


def test_a_broken_file_is_an_error(store: ProjectStore) -> None:
    store.write_config_text("runtime: [not, a, name]\n")
    with pytest.raises(ReviewConfigError, match="cannot be read"):
        load_config(store)


@pytest.mark.parametrize(
    ("config", "asked", "expected"),
    [
        (ReviewConfig(), (None, None), (None, None)),
        (ReviewConfig(runtime="openai", model="gpt-4.1"), (None, None), ("openai", "gpt-4.1")),
        (ReviewConfig(runtime="openai", model="gpt-4.1"), (None, "o3"), ("openai", "o3")),
        (ReviewConfig(runtime="openai", model="gpt-4.1"), ("openai", None), ("openai", "gpt-4.1")),
        # another runtime never inherits a model that belongs to the configured one
        (ReviewConfig(runtime="openai", model="gpt-4.1"), ("anthropic", None), ("anthropic", None)),
        (ReviewConfig(model="gpt-4.1"), ("", " "), (None, "gpt-4.1")),
    ],
)
def test_resolve_agent(
    config: ReviewConfig,
    asked: tuple[str | None, str | None],
    expected: tuple[str | None, str | None],
) -> None:
    assert resolve_agent(config, *asked) == expected


def test_turned_off_databases_are_unavailable(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str] = []

    class Stub:
        def close(self) -> None:
            pass

    def fake_connector_for(name: str) -> Stub:
        built.append(name)
        return Stub()

    monkeypatch.setattr("literate.core.review_config.connector_for", fake_connector_for)
    save_config(store, {"databases": ["arxiv"]}, by="dana")
    provider = review_connectors(store)
    with pytest.raises(ConnectorUnavailableError, match=TURNED_OFF):
        provider("pubmed")
    availability = database_availability(provider)  # type: ignore[arg-type]
    assert availability["arxiv"] is None and availability["pubmed"] == TURNED_OFF
    assert built == ["arxiv"]  # a turned-off database is never built


def test_every_database_when_none_chosen(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("literate.core.review_config.connector_for", lambda name: name)
    assert review_connectors(store)("scopus") == "scopus"  # type: ignore[comparison-overlap]


def test_a_local_address_is_an_http_url(store: ProjectStore) -> None:
    saved = save_config(
        store,
        {"runtime": "local", "model": "llama3.1", "base_url": "http://localhost:11434/v1/"},
        by="dana",
    )
    assert saved.base_url == "http://localhost:11434/v1"  # the trailing slash is dropped
    with pytest.raises(ReviewConfigError, match="not an http"):
        save_config(store, {"runtime": "local", "base_url": "file:///etc/passwd"}, by="dana")
    with pytest.raises(ReviewConfigError, match="not an http"):
        save_config(store, {"runtime": "local", "base_url": "localhost:11434"}, by="dana")


def test_runtime_options() -> None:
    config = ReviewConfig(runtime="local", model="llama3.1", base_url="http://box:8000/v1")
    assert runtime_options(config, "local", "llama3.1") == {
        "model": "llama3.1",
        "base_url": "http://box:8000/v1",
    }
    assert runtime_options(ReviewConfig(), "local", None) == {"model": None}
    assert runtime_options(config, "openai", "gpt-4.1") == {}


def _spend(store: ProjectStore, usd: float) -> None:
    store.append(
        "costs",
        CostRecord(
            runtime="openai", model="gpt-4.1", tokens_in=1, tokens_out=1, usd=usd, prompt_hash="h"
        ),
    )


def test_the_review_budget_caps_runs_and_the_server_is_the_default(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    assert review_budget(load_config(store)) == 25.0
    saved = save_config(store, {"budget_usd": 5}, by="dana")
    assert saved.budget_usd == 5.0 and review_budget(saved) == 5.0
    assert store.read("events")[-1].data["budget_usd"] == 5.0
    assert review_budget(save_config(store, {"budget_usd": None}, by="dana")) == 25.0


def test_a_lowered_server_ceiling_wins(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    saved = save_config(store, {"budget_usd": 20}, by="dana")
    monkeypatch.setenv("LITERATE_BUDGET_USD", "10")
    assert review_budget(saved) == 10.0


@pytest.mark.parametrize(
    ("budget", "reason"),
    [
        (30, "above this server's ceiling of $25.00"),
        (1, "below the $2.50 this review has already spent"),
    ],
)
def test_a_budget_out_of_bounds_writes_nothing(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch, budget: float, reason: str
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    _spend(store, 2.5)
    with pytest.raises(ReviewConfigError, match=reason.replace("$", r"\$")):
        save_config(store, {"budget_usd": budget}, by="dana")
    assert load_config(store).budget_usd is None
    assert not any(e.kind == CONFIG_EVENT for e in store.read("events"))


@pytest.mark.parametrize("bad", [-1, float("inf"), float("nan")])
def test_a_budget_is_a_finite_non_negative_number(store: ProjectStore, bad: float) -> None:
    with pytest.raises(ReviewConfigError):
        save_config(store, {"budget_usd": bad}, by="dana")


def test_an_unchanged_budget_never_blocks_another_change(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    save_config(store, {"budget_usd": 3}, by="dana")
    _spend(store, 4.0)  # spending can pass a budget set earlier (the last call's estimate was low)
    monkeypatch.setenv("LITERATE_BUDGET_USD", "2")
    saved = save_config(store, {"budget_usd": 3, "model": "gpt-4.1"}, by="dana")
    assert saved.model == "gpt-4.1" and saved.budget_usd == 3.0


def test_a_new_budget_over_an_unreadable_config_is_still_checked(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    store.write_config_text("budget_usd: [broken]\n")
    with pytest.raises(ReviewConfigError, match="ceiling"):
        save_config(store, {"budget_usd": 30}, by="dana")
    assert save_config(store, {"budget_usd": 20}, by="dana").budget_usd == 20.0
