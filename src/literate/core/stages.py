"""The ordered checkpoints of a review and their statuses (SPEC §3.2).

Stages are ``project → scoping → gather → filter → review → appraisal → synthesis → done``.
``gather`` has three sub-steps (upload, search, snowball) and ``filter`` two (``filter``, the
title/abstract phase, and ``filter.fulltext``), each with its own checkpoint, so the machine works
on *checkpoints*. ``ProjectMeta.current_stage`` holds the current checkpoint name.

Not every review type uses every checkpoint: a settings bundle lists the ones its method has
(``ReviewSettings.checkpoints``); :func:`next_checkpoint` skips the others (H8-0, contract C2).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Literal, get_args

CHECKPOINTS: tuple[str, ...] = (
    "project",
    "scoping",
    "gather.upload",
    "gather.search",
    "gather.snowball",
    "filter",
    "filter.fulltext",
    "review",
    "appraisal",
    "synthesis",
    "done",
)
STAGES: tuple[str, ...] = (
    "project",
    "scoping",
    "gather",
    "filter",
    "review",
    "appraisal",
    "synthesis",
    "done",
)
FULLTEXT = "filter.fulltext"
"""The full-text screening checkpoint of a systematic review (H8-3)."""
APPRAISAL = "appraisal"
"""The quality appraisal checkpoint of a systematic review (H8-5)."""

Status = Literal["not_started", "drafting", "awaiting_review", "approved", "sent_back", "failed"]
STATUSES: tuple[str, ...] = get_args(Status)


def is_checkpoint(name: str) -> bool:
    """Whether ``name`` is one of :data:`CHECKPOINTS`."""
    return name in CHECKPOINTS


def stage_of(checkpoint: str) -> str:
    """The stage a checkpoint belongs to: ``gather.search`` → ``gather``; others map to themselves.

    Raises:
        ValueError: ``checkpoint`` is not a known checkpoint.
    """
    if checkpoint not in CHECKPOINTS:
        raise ValueError(f"unknown checkpoint {checkpoint!r}; expected one of {CHECKPOINTS}")
    return checkpoint.split(".", 1)[0]


def next_checkpoint(checkpoint: str, used: Collection[str] | None = None) -> str | None:
    """The checkpoint after ``checkpoint``, or ``None`` for ``done``.

    ``used`` is the review type's checkpoints (``ReviewSettings.checkpoints``); any checkpoint not
    in it is skipped. ``None`` means every checkpoint.

    Raises:
        ValueError: ``checkpoint`` is not a known checkpoint.
    """
    if checkpoint not in CHECKPOINTS:
        raise ValueError(f"unknown checkpoint {checkpoint!r}; expected one of {CHECKPOINTS}")
    for following in CHECKPOINTS[CHECKPOINTS.index(checkpoint) + 1 :]:
        if used is None or following in used or following == "done":
            return following
    return None
