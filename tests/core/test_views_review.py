"""The review view carries the adopted questions and the included papers (H5-3c)."""

from __future__ import annotations

from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.views import checkpoint_view
from tests.stages import test_review


def test_the_review_view_lists_the_questions_and_the_included_papers(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "rev", "Review", "scoping")
    test_review._to_review(flow, start=False)
    view = checkpoint_view(flow.store, "review")
    assert view.facts["questions"] == [
        {"id": "Q1", "text": "Which benchmark is used?", "answer_type": "text", "categories": []},
        {"id": "Q2", "text": "Is the code released?", "answer_type": "yes_no", "categories": []},
        {
            "id": "Q3",
            "text": "Which task family?",
            "answer_type": "category",
            "categories": ["QA", "Other"],
        },
    ]
    assert sorted(view.facts["included"]) == ["p-blank", "p-long", "p-two"]  # p-out excluded
    assert not any(line.startswith(("questions", "included")) for line in view.lines)


def test_nothing_adopted_nothing_included(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "new", "New", "scoping")
    view = checkpoint_view(flow.store, "review")
    assert view.facts["questions"] == [] and view.facts["included"] == []
