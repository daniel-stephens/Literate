"""A model connection as a run uses it (H13-6a): its runtime, options and prices, and a config
naming one outside the server."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.api.context import InputError, runtime_chooser
from literate.core.review_config import save_config
from literate.core.store import ProjectStore
from literate.runtime.connection import ModelConnection
from literate.runtime.select import make_runtime

KEY = "sk-connection-test-0000"


def test_each_kind_maps_onto_an_existing_adapter_and_never_prints_its_key() -> None:
    openai = ModelConnection("a", "openai", "gpt-4.1", "api.openai.com", api_key=KEY)
    assert openai.runtime == "openai" and openai.options() == {"model": "gpt-4.1", "api_key": KEY}
    assert KEY not in repr(openai) and not openai.priced and not openai.free
    local = ModelConnection("b", "openai-compatible", "llama", "gpu", "http://gpu/v1", local=True)
    assert (
        local.runtime == "local" and local.free and local.options()["base_url"] == "http://gpu/v1"
    )
    gateway = ModelConnection("c", "openai-compatible", "m", "gw", "https://gw/v1", None, 1.0, 2.0)
    assert not gateway.free and gateway.prices() == {"m": (1.0, 2.0)}
    assert gateway.options()["free"] is False
    zero = ModelConnection("d", "anthropic", "claude-x", "h", price_in=0.0, price_out=0.0)
    assert zero.runtime == "anthropic" and zero.free


def test_a_config_naming_a_connection_is_refused_without_the_server(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", name="Demo", review_type="scoping")
    save_config(store, {"connection": 3}, by="dana")
    with pytest.raises(InputError, match="only on the server"):
        runtime_chooser(make_runtime)(store, None, None)
