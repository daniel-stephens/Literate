"""A review's runtime, model and budget: config.yaml, its events, how runs read it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from literate.core.machine import ApprovalError
from literate.core.models import CostRecord
from literate.core.review_config import (
    CONFIG_EVENT,
    ReviewConfig,
    ReviewConfigError,
    load_config,
    resolve_agent,
    review_budget,
    runtime_options,
    save_config,
)
from literate.core.store import ProjectStore


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", name="Demo", review_type="scoping")


def test_no_file_is_the_server_default(store: ProjectStore) -> None:
    assert load_config(store) == ReviewConfig(runtime=None, model=None)


def test_save_writes_the_file_and_an_event(store: ProjectStore) -> None:
    saved = save_config(store, {"runtime": "openai", "model": " gpt-4.1 "}, by="dana")
    assert saved == ReviewConfig(runtime="openai", model="gpt-4.1")
    assert load_config(ProjectStore.open(store.path.parent, "demo")) == saved
    event = store.read("events")[-1]
    assert event.kind == CONFIG_EVENT and event.by == "dana"
    assert event.data == {
        "runtime": "openai",
        "model": "gpt-4.1",
        "base_url": None,
        "databases": None,
        "connection": None,
        "tasks": {},
        "budget_usd": None,
    }


def test_blank_values_are_the_default(store: ProjectStore) -> None:
    assert save_config(store, {"runtime": " ", "model": ""}, by="dana") == ReviewConfig()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"runtime": "gpt"}, "unknown runtime 'gpt'"),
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


@pytest.mark.parametrize(
    "databases", [["arxiv", "openalex"], ["jstor"], [], "arxiv", {"any": "shape"}, None]
)
def test_a_config_stored_with_databases_still_loads(store: ProjectStore, databases: object) -> None:
    # #974: the connectors were taken out with no migration; the old value is read and ignored
    store.write_config_text(yaml.safe_dump({"model": "gpt-4.1", "databases": databases}))
    config = load_config(store)
    assert config == ReviewConfig(model="gpt-4.1") and config.databases is None


def test_databases_sent_with_a_change_are_ignored(store: ProjectStore) -> None:
    saved = save_config(store, {"model": "gpt-4.1", "databases": ["jstor"]}, by="dana")
    assert saved.databases is None
    assert store.read("events")[-1].data["databases"] is None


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
