"""The filter and review views carry the adopted protocol's criteria and questions (H5-3)."""

from __future__ import annotations

from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.views import checkpoint_view
from tests.stages import test_filter


def test_the_filter_view_lists_the_adopted_criteria(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "lib", "Library", "scoping")
    test_filter._to_filter(flow, start=False)
    view = checkpoint_view(flow.store, "filter")
    assert view.facts["criteria"] == [
        {"id": "I1", "kind": "inclusion", "text": "Evaluates an LLM"},
        {"id": "E1", "kind": "exclusion", "text": "Not in English"},
    ]
    assert not any(line.startswith("criteria") for line in view.lines)  # JSON only


def test_no_adopted_protocol_means_no_criteria(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "new", "New", "scoping")
    assert checkpoint_view(flow.store, "filter").facts["criteria"] == []
