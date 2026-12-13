"""Per-checkpoint tool allowlists (issue #12, H0-6a)."""

import pytest

from literate.core.stages import CHECKPOINTS
from literate.tools.allowlists import (
    ALLOWLISTS,
    READ_TOOLS,
    allowed_tools,
    ordered_allowed_tools,
)
from literate.tools.registry import RESERVED_NAMES


def test_every_checkpoint_has_an_allowlist() -> None:
    assert set(ALLOWLISTS) == set(CHECKPOINTS) - {"done"}
    for checkpoint, names in ALLOWLISTS.items():
        assert isinstance(names, frozenset), checkpoint
        assert not names & RESERVED_NAMES, checkpoint  # design rule 1: no approve tool, ever
        assert allowed_tools(checkpoint) == names
        assert ordered_allowed_tools(checkpoint) == sorted(names)


def test_allowlists_follow_the_spec_table() -> None:
    # SPEC §3.8: which agent drafts what
    assert allowed_tools("project") == frozenset()
    assert "record_decision" in allowed_tools("filter")
    assert "record_answer" not in allowed_tools("filter")
    assert "record_answer" in allowed_tools("review")
    assert "record_decision" not in allowed_tools("review")
    assert "search_database" in allowed_tools("gather.search")
    assert "search_database" not in allowed_tools("gather.snowball")
    assert {"fetch_references", "fetch_citations"} <= allowed_tools("gather.snowball")
    assert {"fetch_references", "fetch_citations"} & allowed_tools("gather.search") == set()
    # nothing an agent writes is final (SPEC §3.5): only drafts and records, no approve
    for checkpoint in ("scoping", "filter", "review", "synthesis"):
        assert "write_draft" in allowed_tools(checkpoint)
        assert "read_brief" in allowed_tools(checkpoint)  # design rule 6: the shared brief
    # recording tools stay with their stage
    for checkpoint, names in ALLOWLISTS.items():
        if checkpoint not in ("filter", "filter.fulltext"):
            assert "record_decision" not in names, checkpoint
        if checkpoint not in ("review",):
            assert "record_answer" not in names, checkpoint


def test_unknown_checkpoint() -> None:
    with pytest.raises(ValueError, match="no tool allowlist"):
        allowed_tools("done")
    with pytest.raises(ValueError, match="no tool allowlist"):
        allowed_tools("gather")  # the stage, not a checkpoint
    with pytest.raises(ValueError):
        ordered_allowed_tools("nonsense")


def test_chat_context_reads_only() -> None:
    assert allowed_tools("chat") == READ_TOOLS
    assert "chat" not in ALLOWLISTS  # a context, not a checkpoint


def test_systematic_title_abstract_screening_reads_no_full_text() -> None:
    # H8-0 contract C10: the title/abstract phase of a systematic review reads titles and
    # abstracts only, so its methods can say so; full text is for filter.fulltext
    for tool in ("read_paper_pages", "search_paper_text"):
        assert tool in allowed_tools("filter")
        assert tool in allowed_tools("filter", "scoping")
        assert tool not in allowed_tools("filter", "systematic")
        assert tool in allowed_tools("filter.fulltext", "systematic")
    assert "record_decision" in allowed_tools("filter", "systematic")
