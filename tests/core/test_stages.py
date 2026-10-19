"""Checkpoint order and helpers (issue #6, H0-3)."""

import pytest

from literate.core.stages import (
    CHECKPOINTS,
    STAGES,
    STATUSES,
    is_checkpoint,
    next_checkpoint,
    stage_of,
)


def test_checkpoint_order() -> None:
    assert CHECKPOINTS == (
        "project",
        "scoping",
        "gather.upload",
        "gather.search",
        "gather.snowball",
        "filter",
        "review",
        "synthesis",
        "done",
    )
    assert STAGES == ("project", "scoping", "gather", "filter", "review", "synthesis", "done")
    assert tuple(dict.fromkeys(stage_of(c) for c in CHECKPOINTS)) == STAGES
    assert next_checkpoint("project") == "scoping"
    assert next_checkpoint("scoping") == "gather.upload"
    assert next_checkpoint("gather.snowball") == "filter"
    assert next_checkpoint("synthesis") == "done"
    assert next_checkpoint("done") is None
    assert set(STATUSES) == {
        "not_started",
        "drafting",
        "awaiting_review",
        "approved",
        "sent_back",
        "failed",
    }


def test_stage_of() -> None:
    assert stage_of("gather.search") == "gather"
    assert stage_of("gather.upload") == "gather"
    assert stage_of("filter") == "filter"
    assert is_checkpoint("gather.search")
    assert not is_checkpoint("gather")
    with pytest.raises(ValueError, match="unknown checkpoint"):
        stage_of("gather")
    with pytest.raises(ValueError, match="unknown checkpoint"):
        next_checkpoint("nope")
