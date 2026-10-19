"""The ordered checkpoints of a review and their statuses (SPEC §3.2).

Stages are ``project → scoping → gather → filter → review → synthesis → done``. ``gather`` has three
sub-steps (upload, search, snowball), each with its own checkpoint, so the machine works on
*checkpoints*: ``gather.upload``, ``gather.search`` and ``gather.snowball`` sit between ``scoping``
and ``filter``. ``ProjectMeta.current_stage`` holds the current checkpoint name.
"""

from __future__ import annotations

from typing import Literal, get_args

CHECKPOINTS: tuple[str, ...] = (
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
STAGES: tuple[str, ...] = ("project", "scoping", "gather", "filter", "review", "synthesis", "done")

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


def next_checkpoint(checkpoint: str) -> str | None:
    """The checkpoint after ``checkpoint``, or ``None`` for ``done``.

    Raises:
        ValueError: ``checkpoint`` is not a known checkpoint.
    """
    if checkpoint not in CHECKPOINTS:
        raise ValueError(f"unknown checkpoint {checkpoint!r}; expected one of {CHECKPOINTS}")
    index = CHECKPOINTS.index(checkpoint)
    return CHECKPOINTS[index + 1] if index + 1 < len(CHECKPOINTS) else None
