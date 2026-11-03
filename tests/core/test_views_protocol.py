"""The filter and review views carry the adopted protocol's criteria and questions (H5-3)."""

from __future__ import annotations

import json
from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.protocol import protocol_from_yaml
from literate.core.views import checkpoint_view
from tests.stages import test_filter
from tests.stages.test_review import _to_review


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


def test_the_scoping_view_carries_the_protocol_as_data(tmp_path: Path) -> None:
    """The web form edits the structured protocol, not the YAML (H1-12b)."""
    flow = ProjectFlow.create(tmp_path, "own", "Own", "scoping")
    flow.approve("project", by="dana")
    flow.edit_protocol(
        'review_question: Why?\nquestions:\n- {id: Q1, text: "How?", answer_type: category,'
        " categories: [a, b]}\ninclusion:\n- {id: I1, text: Fits}\n",
        by="dana",
    )
    view = checkpoint_view(flow.store, "scoping")
    protocol = view.facts["protocol"]
    assert protocol["review_question"] == "Why?"
    assert protocol["questions"][0] == {
        "id": "Q1",
        "text": "How?",
        "answer_type": "category",
        "categories": ["a", "b"],
        "kind": "extract",
        "serves": [],
        "source": "agent",
        "duplicate_of": None,
    }
    assert protocol["inclusion"] == [{"id": "I1", "text": "Fits"}]
    assert not any(line.startswith("protocol") for line in view.lines)  # JSON only


def test_an_unreadable_protocol_file_has_no_data(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "bad", "Bad", "scoping")
    flow.store.write_version("protocol", "review_question: [unclosed\n")
    view = checkpoint_view(flow.store, "scoping")
    assert view.facts["version"] == 1 and "protocol" not in view.facts


def test_the_form_s_json_round_trips(tmp_path: Path) -> None:
    """What the web form saves (the view's protocol as indented JSON) is read back unchanged."""
    flow = ProjectFlow.create(tmp_path, "rt", "Round trip", "scoping")
    _to_review(flow, start=False, blank=False)
    data = checkpoint_view(flow.store, "scoping").facts["protocol"]
    adopted = protocol_from_yaml(
        flow.store.read_version("protocol", flow.store.meta.protocol_version)
    )
    assert protocol_from_yaml(json.dumps(data, indent=2) + "\n") == adopted
