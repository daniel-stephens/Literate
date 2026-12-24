"""The gap analysis of a gathered library (SPEC §7, H13-2).

Once papers are gathered, the gap agent (:mod:`literate.stages.gaps`) reads the adopted protocol
and the library and says what the library lacks: a topic the question names and few papers cover,
a method, a population or setting, a period, a kind of source, a perspective. It works without the
person's view of the library (no brief, chat, notes or decisions), so its reading is independent
of theirs. Each gap is a suggestion: a person accepts it (they agree the library lacks it) or
dismisses it, with an optional note (:func:`decide_gap`). Nothing changes the library by itself.

The analysis is a versioned document (``searches/gaps.vNNN.yaml``); the decisions are events
(``gap.accepted`` / ``gap.dismissed``), newest per gap, read back by :func:`gap_decisions`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from literate.core.decisions import DecisionError, is_person
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Event
from literate.core.store_api import Store

MAX_GAPS = 12
MAX_TERMS = 10
MAX_TERM = 200
MAX_TEXT = 1000
MAX_NOTE = 1000
GAP_ACCEPTED = "gap.accepted"
GAP_DISMISSED = "gap.dismissed"
_NOT_BLANK = r"\S"
_ERROR_CHARS = 300

Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT, pattern=_NOT_BLANK)]
Term = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TERM, pattern=_NOT_BLANK)]
GapKind = Literal["topic", "method", "population", "period", "source", "perspective", "other"]
GAP_KINDS: dict[str, str] = {
    "topic": "A topic",
    "method": "A method or study design",
    "population": "A population or setting",
    "period": "A period",
    "source": "A kind of source",
    "perspective": "A perspective",
    "other": "Something else",
}
"""Each kind of gap and how it is named to a person."""
GapDecision = Literal["accepted", "dismissed"]


class GapError(ValueError):
    """A gap analysis file or agent output that cannot be read, or a decision on no such gap."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Gap(_Frozen):
    """One thing the library lacks, as the gap agent reads it."""

    id: str = Field(pattern=r"^G[1-9]\d*$")
    kind: GapKind
    missing: Text
    """What the library lacks."""
    why: Text
    """Why that matters to the review question."""
    evidence: Text
    """What in the library shows it (for example how many papers touch it)."""
    terms: tuple[Term, ...] = Field(default=(), max_length=MAX_TERMS)
    """Search terms that would find papers filling it."""


class GapAnalysis(_Frozen):
    """One analysis: what ``gaps.vNNN.yaml`` holds."""

    protocol_version: int = Field(ge=1)
    library_size: int = Field(ge=1)
    """How many papers the library held when it was read."""
    gaps: tuple[Gap, ...] = Field(default=(), max_length=MAX_GAPS)
    notes: Text | None = None


class DecidedGap(BaseModel):
    """A person's standing decision on one gap."""

    model_config = ConfigDict(frozen=True)

    gap: str
    decision: GapDecision
    by: str
    note: str | None = None


def _string(max_length: int) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": max_length, "pattern": _NOT_BLANK}


GAP_AGENT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "gaps": {
            "type": "array",
            "maxItems": MAX_GAPS,
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(GAP_KINDS)},
                    "missing": _string(MAX_TEXT),
                    "why": _string(MAX_TEXT),
                    "evidence": _string(MAX_TEXT),
                    "terms": {"type": "array", "maxItems": MAX_TERMS, "items": _string(MAX_TERM)},
                },
                "required": ["kind", "missing", "why", "evidence"],
                "additionalProperties": False,
            },
        },
        "notes": _string(MAX_TEXT),
    },
    "required": ["gaps"],
    "additionalProperties": False,
}
"""What the gap agent submits. Ids (G1, G2, …) are given by code, in the order submitted. An
empty list is a valid answer: the agent found nothing the library lacks."""


def analysis_from_output(output: Any, protocol_version: int, library_size: int) -> GapAnalysis:
    """The agent's output as an analysis of a library of ``library_size`` papers.

    Raises:
        GapError: the output breaks :data:`GAP_AGENT_OUTPUT_SCHEMA` or the model.
    """
    try:
        jsonschema.validate(output, GAP_AGENT_OUTPUT_SCHEMA)
        gaps = [{"id": f"G{n}", **gap} for n, gap in enumerate(output["gaps"], start=1)]
        return GapAnalysis.model_validate(
            {
                "protocol_version": protocol_version,
                "library_size": library_size,
                "gaps": gaps,
                "notes": output.get("notes"),
            }
        )
    except (jsonschema.ValidationError, ValidationError) as exc:
        raise GapError(f"invalid gap agent output: {_short(exc)}") from exc


def analysis_to_yaml(analysis: GapAnalysis) -> str:
    """``analysis`` as YAML, keys in model order; :func:`analysis_from_yaml` reverses it."""
    return yaml.safe_dump(
        analysis.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100
    )


def analysis_from_yaml(text: str) -> GapAnalysis:
    """Parse an analysis file.

    Raises:
        GapError: not YAML, or the content breaks the model.
    """
    try:
        return GapAnalysis.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValidationError) as exc:
        raise GapError(f"invalid gap analysis: {_short(exc)}") from exc


def latest_analysis(store: Store) -> tuple[int, GapAnalysis] | None:
    """The newest analysis and its version; ``None`` when none was made.

    Raises:
        GapError: the newest file cannot be read.
    """
    latest = store.read_latest("gap_analysis")
    return None if latest is None else (latest[0], analysis_from_yaml(latest[1]))


def gap_decisions(store: Store, version: int) -> dict[str, DecidedGap]:
    """Each gap of analysis ``version`` a person has decided, with their newest decision."""
    decided: dict[str, DecidedGap] = {}
    for event in store.read("events"):
        if event.kind not in (GAP_ACCEPTED, GAP_DISMISSED) or event.data.get("version") != version:
            continue
        gap = str(event.data.get("gap"))
        note = event.data.get("note")
        decided[gap] = DecidedGap(
            gap=gap,
            decision="accepted" if event.kind == GAP_ACCEPTED else "dismissed",
            by=event.by or "",
            note=note if isinstance(note, str) else None,
        )
    return decided


def decide_gap(
    store: Store, version: int, gap: str, decision: GapDecision, by: str, note: str | None = None
) -> DecidedGap:
    """Record a person's decision on one gap of the latest analysis.

    Accepting says the person agrees the library lacks it; dismissing says they do not, or that
    it is outside the review. A later decision on the same gap replaces the earlier one.

    Raises:
        DecisionError: ``by`` is not a person's id.
        TransitionError: there is no analysis, ``version`` is not the latest, or the protocol
            was amended since the analysis was made (its gaps were measured against another
            scope: run it again).
        GapError: the analysis has no such gap, or the note is too long.
    """
    if not is_person(by):
        raise DecisionError(f"accepting or dismissing a gap needs a person's id, got {by!r}")
    latest = latest_analysis(store)
    if latest is None:
        raise TransitionError("there is no gap analysis to decide on; run it first")
    if version != latest[0]:
        raise TransitionError(
            f"gap analysis v{version} is not the latest (v{latest[0]}); decide on the latest"
        )
    adopted = store.meta.protocol_version
    if latest[1].protocol_version != adopted:
        raise TransitionError(
            f"gap analysis v{version} was made for protocol v{latest[1].protocol_version}; the "
            f"protocol is now v{adopted}: run the gap analysis again"
        )
    if gap not in {g.id for g in latest[1].gaps}:
        raise GapError(f"gap analysis v{version} has no gap {gap!r}")
    text = " ".join(note.split()) if note else ""
    if len(text) > MAX_NOTE:
        raise GapError(f"the note is longer than {MAX_NOTE} characters")
    store.append(
        "events",
        Event(
            kind=GAP_ACCEPTED if decision == "accepted" else GAP_DISMISSED,
            stage=StageMachine(store).current_checkpoint,  # as the analysis's own events
            by=by,
            data={"version": version, "gap": gap, "note": text or None},
        ),
    )
    return DecidedGap(gap=gap, decision=decision, by=by, note=text or None)


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"
