"""The grounded interview's state: ten slots, each with a status, a source and the person's words.

Only :mod:`literate.stages.grounded.updater` changes a slot's status. This module defines the shape,
when a slot is done, the lettered options code may show, a plain-language line per slot, and saving
the state as a versioned project document (``scoping_state``).
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from literate.core.store_api import Store

Status = Literal["empty", "inferred_unconfirmed", "confirmed", "skipped"]
Source = Literal["user", "seed_paper", "derived"]
EntryMode = Literal["vague_topic", "clear_question", "seed_papers", "hurried"]
Purpose = Literal[
    "landscape_mapping",
    "effectiveness",
    "risk_or_association",
    "experiences_views",
    "methods_or_measurement",
]
PURPOSES: tuple[str, ...] = get_args(Purpose)
ReviewType = Literal["systematic", "scoping", "rapid"]
Phase = Literal["interviewing", "awaiting_approval", "approved"]

STATE_KIND: Literal["scoping_state"] = "scoping_state"

TEXT_SLOTS = ("purpose", "subject_context", "focus_intervention", "comparison_baseline")
LIST_SLOTS = ("outcomes_extraction", "near_misses")
PROTECTED = ("date_range", "evidence_types", "geography_language", "resources")
SLOTS = (
    "purpose",
    "subject_context",
    "focus_intervention",
    "outcomes_extraction",
    "comparison_baseline",
    "date_range",
    "evidence_types",
    "geography_language",
    "near_misses",
    "resources",
)
"""The ten slots in question order (Q1 to Q10)."""

_M = ConfigDict(extra="forbid")


class Slot(BaseModel):
    """What every slot carries: its status, where its value came from and the person's words."""

    model_config = _M
    status: Status = "empty"
    source: Source | None = None
    evidence: list[str] = Field(default_factory=list)

    def value_fields(self) -> dict[str, Any]:
        """The slot's value, without its status, source and evidence."""
        return self.model_dump(exclude={"status", "source", "evidence"})


class TextSlot(Slot):
    """One free-text value (purpose holds one of :data:`PURPOSES`)."""

    value: str | None = None


class ListSlot(Slot):
    """A list of values, each in the person's words."""

    value: list[str] = Field(default_factory=list)


class DateRange(Slot):
    """Publication years; ``unrestricted`` only when the person said there is no limit."""

    start_year: int | None = None
    end_year: int | None = None
    unrestricted: bool = False


class EvidenceTypes(Slot):
    """Types of evidence to include and to leave out."""

    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    unrestricted: bool = False


class GeographyLanguage(Slot):
    """Places and languages; each may be "any", but only in the person's words."""

    regions: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    any_region: bool = False
    any_language: bool = False


class Resources(Slot):
    """How many people screen, how long they have, and (optionally) what the result is for."""

    screeners: int | None = None
    deadline_weeks: float | None = None
    goal: str | None = None


class SeedPaper(BaseModel):
    """A paper the person pasted or attached. Unknown fields stay ``None``, never guessed."""

    model_config = _M
    title: str | None = None
    year: int | None = None
    evidence_type: str | None = None
    region: str | None = None
    language: str | None = None
    summary: str | None = None


class Ambiguity(BaseModel):
    """A vague word in a slot; ``definition`` is the person's own words."""

    model_config = _M
    term: str
    field: str
    resolved: bool = False
    definition: str | None = None


class Flag(BaseModel):
    """A gate's finding, open until the person resolves it."""

    model_config = _M
    id: str
    gate: str
    fields: list[str]
    message: str
    suggested_review_type: ReviewType | None = None
    status: Literal["open", "accepted_as_is"] = "open"
    user_words: str | None = None


class InterviewState(BaseModel):
    """The whole interview. The conversation is not consulted; this is the source of truth."""

    model_config = _M
    entry_mode: EntryMode | None = None
    purpose: TextSlot = Field(default_factory=TextSlot)
    subject_context: TextSlot = Field(default_factory=TextSlot)
    focus_intervention: TextSlot = Field(default_factory=TextSlot)
    outcomes_extraction: ListSlot = Field(default_factory=ListSlot)
    comparison_baseline: TextSlot = Field(default_factory=TextSlot)
    date_range: DateRange = Field(default_factory=DateRange)
    evidence_types: EvidenceTypes = Field(default_factory=EvidenceTypes)
    geography_language: GeographyLanguage = Field(default_factory=GeographyLanguage)
    near_misses: ListSlot = Field(default_factory=ListSlot)
    resources: Resources = Field(default_factory=Resources)
    seed_papers: list[SeedPaper] = Field(default_factory=list)
    recommended_review_type: ReviewType | None = None
    user_review_type: ReviewType | None = None
    validation_flags: list[Flag] = Field(default_factory=list)
    ambiguities: list[Ambiguity] = Field(default_factory=list)
    main_question: str | None = None
    sub_questions: list[str] = Field(default_factory=list)
    phase: Phase = "interviewing"
    turn: int = 0
    version: int = 1
    shown_for_confirmation: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Slot -> the value shown for the person to confirm in the last agent message."""
    options_offered: list[str] = Field(default_factory=list)
    """Slots whose lettered options were shown in the last agent message."""
    delegated: list[str] = Field(default_factory=list)
    gates_due: bool = False
    """Set when a confirmed value changes: the gates must run again before a new draft."""

    def slot(self, name: str) -> Slot:
        """The slot called ``name``."""
        if name not in SLOTS:
            raise KeyError(f"unknown slot {name!r}")
        value: Slot = getattr(self, name)
        return value


def missing_parts(state: InterviewState, name: str) -> list[str]:
    """The parts of slot ``name`` that still need an answer (empty when the value is whole)."""
    s = state.slot(name)
    if isinstance(s, DateRange):
        has = s.unrestricted or s.start_year is not None or s.end_year is not None
        return [] if has else ["years"]
    if isinstance(s, EvidenceTypes):
        return [] if s.unrestricted or s.include else ["included types"]
    if isinstance(s, GeographyLanguage):
        return [
            p
            for p, ok in (
                ("places", s.regions or s.any_region),
                ("languages", s.languages or s.any_language),
            )
            if not ok
        ]
    if isinstance(s, Resources):
        return [
            p for p, v in (("screeners", s.screeners), ("deadline", s.deadline_weeks)) if v is None
        ]
    if isinstance(s, ListSlot):
        return [] if s.value else ["value"]
    assert isinstance(s, TextSlot)
    return [] if s.value else ["value"]


def slot_done(state: InterviewState, name: str) -> bool:
    """A slot is done when confirmed with no missing part, or skipped; a protected slot is never
    done by being skipped (it can only be answered, "no limit" included)."""
    s = state.slot(name)
    if s.status == "skipped" and name not in PROTECTED:
        return True
    return s.status == "confirmed" and not missing_parts(state, name)


OPTIONS: dict[str, dict[str, tuple[str, dict[str, Any]]]] = {
    "date_range": {
        "a": ("No limit on years", {"unrestricted": True}),
        "b": ("The last 10 years", {"last_years": 10}),
        "c": ("From a year you name", {}),
    },
    "evidence_types": {
        "a": ("Controlled trials only", {"include": ["controlled trials"]}),
        "b": ("Any study that collected data", {"include": ["any study that collected data"]}),
        "c": (
            "Those, plus government and agency reports",
            {"include": ["any study that collected data", "government and agency reports"]},
        ),
    },
    "geography_language": {
        "a": (
            "United States, in English",
            {"regions": ["United States"], "languages": ["English"]},
        ),
        "b": ("Any country, in English", {"any_region": True, "languages": ["English"]}),
        "c": ("Any country, any language", {"any_region": True, "any_language": True}),
    },
}
"""Lettered examples code shows for a delegated slot; none is marked as recommended. Resources get
none: only the person knows them. An option with no values (dates, c) asks for the missing value."""


def render_slot(state: InterviewState, name: str) -> str:
    """One plain-language line for slot ``name``, as shown in a read-back or the draft."""
    s = state.slot(name)
    if s.status == "skipped":
        return "Not discussed"
    if isinstance(s, DateRange):
        if s.unrestricted:
            return "Any year"
        if s.start_year and s.end_year:
            return f"{s.start_year} to {s.end_year}"
        if s.start_year:
            return f"{s.start_year} onwards"
        return f"Up to {s.end_year}" if s.end_year else "Not given yet"
    if isinstance(s, EvidenceTypes):
        inc = "any type" if s.unrestricted else ", ".join(s.include) or "not given yet"
        return f"Include {inc}" + (f"; leave out {', '.join(s.exclude)}" if s.exclude else "")
    if isinstance(s, GeographyLanguage):
        places = "any country" if s.any_region else ", ".join(s.regions) or "places not given yet"
        langs = "any language" if s.any_language else ", ".join(s.languages) or "not given yet"
        return f"{places}; languages: {langs}"
    if isinstance(s, Resources):
        who = "not given yet" if s.screeners is None else f"{s.screeners}"
        weeks = "not given yet" if s.deadline_weeks is None else f"{s.deadline_weeks:g} weeks"
        return f"Screeners: {who}; time: {weeks}" + (f"; for: {s.goal}" if s.goal else "")
    if isinstance(s, ListSlot):
        return "; ".join(s.value) or "Not given yet"
    assert isinstance(s, TextSlot)
    return (s.value or "Not given yet").replace("_", " ")


def save_state(store: Store, state: InterviewState) -> int:
    """Save ``state`` as the next ``scoping_state`` version; returns its number."""
    return store.write_version(STATE_KIND, state.model_dump_json(indent=1))


def load_state(store: Store) -> InterviewState:
    """The latest saved state, or a fresh one when none was saved."""
    latest = store.read_latest(STATE_KIND)
    return InterviewState.model_validate_json(latest[1]) if latest else InterviewState()
