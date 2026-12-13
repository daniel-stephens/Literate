"""Which tools each checkpoint's agent may call (SPEC §2 rule 4, §3.5, §3.8).

Allowlists are keyed by *checkpoint* (``gather.search``, not ``gather``) because the gather
sub-steps need different tools. A name here may belong to a tool that is not registered yet (its
backlog item comes later); :class:`literate.tools.registry.StageTools` simply offers the agent the
tools that exist.
"""

from __future__ import annotations

from literate.core.stages import CHECKPOINTS

READ_TOOLS: frozenset[str] = frozenset(
    {"read_brief", "read_protocol", "list_papers", "read_paper_pages", "search_paper_text"}
)
"""The read-only tools from SPEC §3.5 (H0-6b); every drafting checkpoint gets them."""

ALLOWLISTS: dict[str, frozenset[str]] = {
    "project": frozenset(),
    "scoping": READ_TOOLS | {"write_draft"},
    "gather.upload": frozenset({"read_brief", "list_papers"}),
    "gather.search": frozenset({"read_brief", "read_protocol", "search_database", "write_draft"}),
    "gather.snowball": frozenset(
        {"read_brief", "list_papers", "fetch_references", "fetch_citations", "write_draft"}
    ),
    # record_decision and write_draft are not registered in v0: the filter agent's decision comes
    # back through submit_output and code records it (DECISIONS 2026-10-20)
    "filter": READ_TOOLS | {"record_decision", "write_draft"},
    "filter.fulltext": READ_TOOLS | {"record_decision", "write_draft"},
    "review": READ_TOOLS | {"record_answer", "write_draft"},
    "appraisal": READ_TOOLS | {"write_draft"},
    "synthesis": READ_TOOLS | {"write_draft"},
}
"""Tool names per checkpoint; ``done`` has no agent and no entry."""

CONTEXT_ALLOWLISTS: dict[str, frozenset[str]] = {"chat": READ_TOOLS}
"""Agents that are not a checkpoint's drafter: the project chat reads, it never drafts."""


PAGE_TOOLS: frozenset[str] = frozenset({"read_paper_pages", "search_paper_text"})
"""The tools that read a paper's full text."""

TITLE_ABSTRACT_ONLY: frozenset[tuple[str, str]] = frozenset({("systematic", "filter")})
"""(review type, checkpoint) pairs whose agent may not read full text: a systematic review's
title/abstract phase reads titles and abstracts only, so its methods can say so truthfully; a
record without an abstract becomes ``unsure`` and goes on to full text (H8-0, contract C10)."""


def allowed_tools(checkpoint: str, review_type: str | None = None) -> frozenset[str]:
    """The tool names the agent at ``checkpoint`` (or the ``chat`` context) may call.

    ``review_type`` narrows the list where the review type's method requires it
    (:data:`TITLE_ABSTRACT_ONLY`); ``None`` gives the checkpoint's full list.

    Raises:
        ValueError: ``checkpoint`` is not a checkpoint with an agent (``done`` or an unknown name).
    """
    if checkpoint in CONTEXT_ALLOWLISTS:
        return CONTEXT_ALLOWLISTS[checkpoint]
    if checkpoint not in ALLOWLISTS:
        expected = ", ".join([c for c in CHECKPOINTS if c in ALLOWLISTS] + list(CONTEXT_ALLOWLISTS))
        raise ValueError(
            f"no tool allowlist for checkpoint {checkpoint!r}; expected one of {expected}"
        )
    if (review_type, checkpoint) in TITLE_ABSTRACT_ONLY:
        return ALLOWLISTS[checkpoint] - PAGE_TOOLS
    return ALLOWLISTS[checkpoint]


def ordered_allowed_tools(checkpoint: str, review_type: str | None = None) -> list[str]:
    """:func:`allowed_tools` as a sorted list, so tool specs reach the model in one order."""
    return sorted(allowed_tools(checkpoint, review_type))
