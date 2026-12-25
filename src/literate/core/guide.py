"""The screening guide: the person's screening patterns as rules the filter agent reads (H3-4).

The filter agent learns how a person screens through a written guide the person approves, not
through hidden examples (DECISIONS 2026-11-18). A guide is a versioned YAML document,
``protocol/screening-guide.vNNN.yaml``: the protocol version it was written under, who wrote it and
up to :data:`MAX_RULES` rules. Each rule names a criterion id of the protocol, or :data:`GENERAL`
for guidance that cuts across criteria, and the labelled papers it was learned from, so every rule
traces to papers (rule 2).

A version is used only once a person adopts it (a ``guide.adopted`` event, rule 1). A person who
writes a guide by hand adopts it at once (:func:`write_guide`); a version an agent drafts (H3-4b)
waits for :func:`adopt_guide`. :func:`adopted_guide` is the latest adopted version whose protocol
version still has the current criteria; after a criteria amendment there is none.

A guide is learned from the person's labels and their thinking: a note on one decision is the
decision's ``note``; thinking about the screening as a whole is a ``screening.note`` event
(:func:`add_screening_note`, :func:`screening_notes`, H3-4a2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.core.decisions import FILTER, DecisionError, require_person
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Event
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.store import CorruptProjectError, UnknownRecordError
from literate.core.store_api import Store
from literate.core.versions import screening_versions

GENERAL = "general"
"""The criterion of a rule that is not about one criterion."""
MAX_RULES = 30
MAX_RULE_TEXT = 500
MAX_SCREENING_NOTE = 2000
GUIDE_ADOPTED = "guide.adopted"
"""The event a person's adoption of a guide version leaves: ``{"version": n}``."""
SCREENING_NOTE = "screening.note"
"""The event a person's general screening note leaves: ``{"text": …}``."""


class GuideError(ValueError):
    """A guide or a note that cannot be written or adopted; nothing was written."""


class GuideNotFoundError(GuideError):
    """No such guide version."""


class GuideRule(BaseModel):
    """One rule of a screening guide."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = ""
    """``G1``, ``G2``…, given on write in rule order."""
    criterion: str = Field(min_length=1)
    """A protocol criterion id, or :data:`GENERAL`."""
    text: str = Field(min_length=1, max_length=MAX_RULE_TEXT)
    from_papers: tuple[str, ...] = ()
    """The labelled papers the rule was learned from (none for a rule a person wrote freely)."""


class Guide(BaseModel):
    """A screening guide version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    protocol_version: int = Field(ge=1)
    by: str = Field(min_length=1)
    rules: tuple[GuideRule, ...] = Field(default=(), max_length=MAX_RULES)


class AdoptedGuide(BaseModel):
    """The guide in force and its version number."""

    model_config = ConfigDict(frozen=True)

    version: int
    guide: Guide


class ScreeningNote(BaseModel):
    """A person's general note on the screening."""

    model_config = ConfigDict(frozen=True)

    text: str
    by: str
    time: datetime


def guide_to_yaml(guide: Guide) -> str:
    """``guide`` as YAML; :func:`guide_from_yaml` reverses it."""
    return yaml.safe_dump(guide.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


def guide_from_yaml(text: str) -> Guide:
    """Parse a guide file.

    Raises:
        GuideError: not YAML, or the content breaks the model.
    """
    try:
        return Guide.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValidationError) as exc:
        raise GuideError(f"invalid screening guide: {_short(exc)}") from exc


def check_guide(
    store: Store, protocol: Protocol, version: int, rules: Sequence[Any], by: str
) -> Guide:
    """A guide of ``rules`` under protocol ``version``, checked and numbered ``G1``….

    ``rules`` are :class:`GuideRule` or mappings with ``criterion``, ``text`` and optionally
    ``from_papers`` (a list). Texts have their whitespace collapsed; a rule's papers are
    deduplicated in order.

    Raises:
        GuideError: more than :data:`MAX_RULES` rules, a rule that is not a mapping or whose
            ``from_papers`` is not a list, a blank or over-long text, a criterion not in
            ``protocol`` and not :data:`GENERAL`, or a paper not in the library.
    """
    if len(rules) > MAX_RULES:
        raise GuideError(f"a guide has at most {MAX_RULES} rules, got {len(rules)}")
    known = {c.id for c in (*protocol.inclusion, *protocol.exclusion)}
    checked = []
    for number, raw in enumerate(rules, start=1):
        where = f"rule {number}"
        if isinstance(raw, GuideRule):
            data = raw.model_dump()
        elif isinstance(raw, Mapping):
            data = dict(raw)
        else:
            raise GuideError(f"{where}: a rule must be a mapping, not {type(raw).__name__}")
        raw_papers = data.get("from_papers") or ()
        if isinstance(raw_papers, str | bytes) or not isinstance(raw_papers, Sequence):
            raise GuideError(f"{where}: from_papers must be a list of paper ids")
        text = " ".join(str(data.get("text") or "").split())
        if not text:
            raise GuideError(f"{where}: the text must not be blank")
        if len(text) > MAX_RULE_TEXT:
            raise GuideError(f"{where}: the text is longer than {MAX_RULE_TEXT} characters")
        criterion = str(data.get("criterion") or "").strip()
        if criterion != GENERAL and criterion not in known:
            allowed = ", ".join([*sorted(known), GENERAL])
            raise GuideError(f"{where}: criterion {criterion!r} is not one of {allowed}")
        papers = list(dict.fromkeys(str(p) for p in raw_papers))
        unknown = [p for p in papers if not store.has_paper(p)]
        if unknown:
            raise GuideError(f"{where}: no paper {unknown[0]!r} in the library")
        checked.append(
            GuideRule(id=f"G{number}", criterion=criterion, text=text, from_papers=tuple(papers))
        )
    return Guide(protocol_version=version, by=by, rules=tuple(checked))


def _require_filter(store: Store) -> tuple[int, Protocol]:
    """The current protocol version and protocol, when the project is at ``filter``.

    Raises:
        TransitionError: the project is not at ``filter`` or has no adopted protocol.
    """
    machine = StageMachine(store)
    if machine.current_checkpoint != FILTER:
        raise TransitionError(
            f"the screening guide is written at {FILTER}; the project is at "
            f"{machine.current_checkpoint} ({machine.status})"
        )
    version = store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    return version, protocol_from_yaml(store.read_version("protocol", version))


def write_guide(store: Store, rules: Sequence[Any], by: str) -> int:
    """A person writes a guide: checked, written as the next version and adopted at once.

    Returns:
        The new version number.

    Raises:
        GuideError: ``by`` is not a person, or a rule is invalid (:func:`check_guide`).
        TransitionError: the project is not at ``filter`` or has no adopted protocol.
        Nothing is written in either case.
    """
    _require_person(by)
    version, protocol = _require_filter(store)
    guide = check_guide(store, protocol, version, rules, by)
    number = store.write_version("guide", guide_to_yaml(guide))
    _adopted(store, number, by)
    return number


def adopt_guide(store: Store, number: int, by: str) -> Guide:
    """A person adopts guide version ``number``, which the filter agent then reads.

    Raises:
        GuideError: ``by`` is not a person, there is no such version, or it was written under a
            protocol whose criteria are no longer current.
        TransitionError: the project is not at ``filter`` or has no adopted protocol.
    """
    _require_person(by)
    _require_filter(store)
    guide = read_guide(store, number)
    if guide.protocol_version not in screening_versions(store):
        raise GuideError(
            f"screening guide v{number} was written for protocol v{guide.protocol_version}, "
            "whose criteria have changed since"
        )
    _adopted(store, number, by)
    return guide


def read_guide(store: Store, number: int) -> Guide:
    """Guide version ``number``.

    Raises:
        GuideNotFoundError: no such version.
        GuideError: its file is not a valid guide.
    """
    try:
        text = store.read_version("guide", number)
    except UnknownRecordError as exc:
        raise GuideNotFoundError(f"no screening guide version {number}") from exc
    except CorruptProjectError as exc:
        raise GuideError(str(exc)) from exc
    return guide_from_yaml(text)


def guide_was_adopted(store: Store) -> bool:
    """Whether a person ever adopted a screening guide in this review, under any criteria: what
    the exports say about how the agent screened (#444)."""
    return any(e.kind == GUIDE_ADOPTED for e in store.read("events"))


def adopted_guide(store: Store) -> AdoptedGuide | None:
    """The latest adopted guide written under a protocol with the current criteria, if any.

    A version whose file cannot be read is passed over, as an older adoption may still hold.
    """
    adopted = [
        int(e.data["version"])
        for e in store.read("events")
        if e.kind == GUIDE_ADOPTED and isinstance(e.data.get("version"), int)
    ]
    current = screening_versions(store)
    for number in reversed(adopted):
        try:
            guide = read_guide(store, number)
        except GuideError:
            continue
        if guide.protocol_version in current:
            return AdoptedGuide(version=number, guide=guide)
    return None


def guide_message(guide: AdoptedGuide) -> str:
    """The guide as the filter agent reads it, after the criteria."""
    lines = [
        f"- {rule.id} ({'general' if rule.criterion == GENERAL else rule.criterion}): {rule.text}"
        for rule in guide.guide.rules
    ]
    return (
        f"Screening guide v{guide.version} (the person's own patterns, approved by them; apply "
        "it when you judge the criteria, and the criteria still decide):\n" + "\n".join(lines)
    )


def add_screening_note(store: Store, text: str, by: str) -> ScreeningNote:
    """A person's note on the screening as a whole, which a guide may be learned from.

    Raises:
        GuideError: ``by`` is not a person, or the text is blank or longer than
            :data:`MAX_SCREENING_NOTE` characters. Nothing is written.
        TransitionError: the project is not at ``filter`` or has no adopted protocol.
    """
    _require_person(by)
    _require_filter(store)
    clean = " ".join(text.split())
    if not clean:
        raise GuideError("the note must not be blank")
    if len(clean) > MAX_SCREENING_NOTE:
        raise GuideError(f"the note is longer than {MAX_SCREENING_NOTE} characters")
    event = Event(kind=SCREENING_NOTE, stage=FILTER, by=by, data={"text": clean})
    store.append("events", event)
    return ScreeningNote(text=clean, by=by, time=event.time)


def screening_notes(store: Store) -> list[ScreeningNote]:
    """Every general screening note, oldest first."""
    return [
        ScreeningNote(text=str(e.data.get("text", "")), by=e.by or "", time=e.time)
        for e in store.read("events")
        if e.kind == SCREENING_NOTE
    ]


def _adopted(store: Store, number: int, by: str) -> None:
    store.append("events", Event(kind=GUIDE_ADOPTED, stage=FILTER, by=by, data={"version": number}))


def _require_person(by: str) -> None:
    try:
        require_person(by)
    except DecisionError as exc:
        raise GuideError(str(exc).replace("a screening decision", "the screening guide")) from exc


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= 300 else text[:299] + "…"
