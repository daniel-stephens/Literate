"""The project brief: the one shared memory of a review (SPEC §2 rule 6).

A Markdown document with fixed ``##`` headings, versioned in ``brief/`` by the store. It is created
with the project, put into every agent's system prompt (``literate.stages.base.build_task``) and
given a new version after every approved checkpoint (``literate.core.flow.ProjectFlow``). The
helpers here only transform text; writing goes through :class:`~literate.core.store.ProjectStore`.
"""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from literate.core.models import ProjectMeta, utcnow
from literate.core.protocol import Protocol
from literate.core.review_types import ReviewSettings

HEADINGS: tuple[str, ...] = ("Project", "Review question", "Decisions so far", "Stage log")
"""The sections every brief has, in order."""

EMPTY_QUESTION = "_Not set yet: the scoping stage drafts it._"
EMPTY_DECISIONS = "_None yet._"
EMPTY_LOG = "_No checkpoint approved yet._"


class BriefMissingError(Exception):
    """The project has no brief version, so an agent call cannot be built."""


class BriefUpdate(BaseModel):
    """What an approval adds to the brief's stage log."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checkpoint: str = Field(min_length=1)
    by: str = Field(min_length=1)
    summary: str = ""
    protocol_version: int = Field(default=0, ge=0)
    time: datetime = Field(default_factory=utcnow)


def initial_brief(meta: ProjectMeta, settings: ReviewSettings) -> str:
    """The first brief: project facts and the settings bundle, with the other sections empty."""
    bundle = (
        f"{settings.name} ({settings.reviewers} reviewer{'s' if settings.reviewers > 1 else ''}; "
        f"human checks: {settings.human_checks}; "
        f"agent may exclude alone: {'yes' if settings.agent_may_exclude_alone else 'no'}; "
        f"quality scoring: {'yes' if settings.quality_scoring else 'no'}; "
        f"checklist: {settings.reporting_checklist}; "
        f"calibration: {settings.calibration_size} papers; "
        f"required fields: {', '.join(settings.required_fields)})"
    )
    name = _one_line(meta.name)  # a newline in the name must not start a "## " line
    project = "\n".join(
        [
            f"- Name: {name}",
            f"- Slug: {meta.slug}",
            f"- Review type: {meta.review_type}",
            f"- Settings bundle: {bundle}",
            f"- Created: {_stamp(meta.created)}",
        ]
    )
    return (
        f"# Brief: {name}\n\n"
        f"## {HEADINGS[0]}\n{project}\n\n"
        f"## {HEADINGS[1]}\n{EMPTY_QUESTION}\n\n"
        f"## {HEADINGS[2]}\n{EMPTY_DECISIONS}\n\n"
        f"## {HEADINGS[3]}\n{EMPTY_LOG}\n"
    )


def section(text: str, heading: str) -> str | None:
    """The body of the ``## heading`` section (without the heading line), or ``None`` if absent."""
    match = _section_pattern(heading).search(text)
    return match.group("body").strip("\n") if match else None


def replace_section(text: str, heading: str, body: str) -> str:
    """``text`` with the body of ``## heading`` replaced by ``body``; the rest is untouched.

    Raises:
        ValueError: the brief has no such section, or ``body`` has a line starting with ``## ``
            (it would add a second section and corrupt the brief).
    """
    if _HEADING_LINE.search(body):
        raise ValueError("a section body must not contain a '## ' heading line")
    match = _section_pattern(heading).search(text)
    if match is None:
        raise ValueError(f"the brief has no section {heading!r}")
    rest = text[match.end("body") :]
    gap = "\n\n" if rest else "\n"  # the last section ends with one newline, like v1
    return text[: match.start("body")] + body.strip("\n") + gap + rest


def append_stage_section(text: str, update: BriefUpdate) -> str:
    """``text`` with one dated line added to the ``Stage log`` section.

    The line is ``- <time> — <checkpoint> approved by <by> (protocol v<n>): <summary>``; the
    placeholder shown before the first approval is removed. Everything outside the stage log is
    byte-for-byte unchanged.
    """
    heading = HEADINGS[3]
    current = section(text, heading)
    if current is None:
        raise ValueError(f"the brief has no section {heading!r}")
    summary = " ".join(update.summary.split()) or "approved"
    line = (
        f"- {_stamp(update.time)} — {update.checkpoint} approved by {update.by} "
        f"(protocol v{update.protocol_version}): {summary}"
    )
    body = line if current.strip() in ("", EMPTY_LOG) else f"{current}\n{line}"
    return replace_section(text, heading, body)


def append_decision(text: str, line: str, time: datetime | None = None) -> str:
    """``text`` with one dated line added to the ``Decisions so far`` section (the placeholder shown
    before the first decision is removed); everything else is unchanged."""
    heading = HEADINGS[2]
    current = section(text, heading)
    if current is None:
        raise ValueError(f"the brief has no section {heading!r}")
    entry = f"- {_stamp(time or utcnow())} — {' '.join(line.split())}"
    body = entry if current.strip() in ("", EMPTY_DECISIONS) else f"{current}\n{entry}"
    return replace_section(text, heading, body)


_HEADING_LINE = re.compile(r"^## ", re.MULTILINE)


def review_question_body(version: int, protocol: Protocol) -> str:
    """The ``Review question`` section for an approved protocol: the review question, research
    questions, questions (each with its kind, answer type and the research questions it serves)
    and criteria."""
    lines = [f"{_one_line(protocol.review_question)} (protocol v{version})"]
    if protocol.research_questions:
        lines += ["", "Research questions:"]
        lines += [f"- {r.id} {_one_line(r.text)}" for r in protocol.research_questions]
    lines += ["", "Questions:"]
    for q in protocol.questions:
        shape = q.answer_type + (f": {_one_line(', '.join(q.categories))}" if q.categories else "")
        serves = f"; serves {', '.join(q.serves)}" if q.serves else ""
        lines.append(f"- {q.id} ({q.kind}, {shape}{serves}) {_one_line(q.text)}")
    for title, items in (("Inclusion", protocol.inclusion), ("Exclusion", protocol.exclusion)):
        if items:
            lines += ["", f"{title}:"] + [f"- {c.id} {_one_line(c.text)}" for c in items]
    if protocol.recommendation is not None:
        rec = protocol.recommendation
        lines += ["", f"Recommended review type: {rec.review_type} ({_one_line(rec.reason)})"]
    return "\n".join(lines)


def _one_line(text: str) -> str:
    """``text`` with every run of whitespace, newlines included, collapsed to one space."""
    return " ".join(text.split())


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _section_pattern(heading: str) -> re.Pattern[str]:
    # the body runs to the next "## " heading or the end of the text; a trailing newline is kept
    # outside the body so that the following heading stays separated
    return re.compile(
        rf"^## {re.escape(heading)}[ \t]*\n(?P<body>.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL
    )
