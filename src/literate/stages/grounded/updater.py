"""The only code that changes a slot's status (H15, plan §4.2).

:func:`apply` takes the extractor's :class:`Proposal` and the person's message and returns the new
state. A protected value (years, evidence types, places, languages, screeners, deadline) is kept
only when its quote is in the person's own words and the value is in the quote; otherwise it is
dropped, never guessed. Pasted papers are masked first, and "you pick" is never consent.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from literate.stages.grounded import grounding as g
from literate.stages.grounded.state import (
    LIST_SLOTS,
    OPTIONS,
    PURPOSES,
    SLOTS,
    TEXT_SLOTS,
    EntryMode,
    InterviewState,
    ListSlot,
    SeedPaper,
    Slot,
    TextSlot,
    missing_parts,
)

_M = ConfigDict(extra="forbid")


class Quoted(BaseModel):
    """A proposed value and the verbatim words behind it (``source`` says whose words)."""

    model_config = _M
    value: str | int | float | bool
    quote: str
    source: Literal["user", "seed_paper"] = "user"


class ListChange(BaseModel):
    """A change to a list: each item carries its own quote."""

    model_config = _M
    mode: Literal["replace", "add", "remove"] = "add"
    items: list[Quoted] = Field(default_factory=list)


class DatesProposal(BaseModel):
    """Proposed publication years."""

    model_config = _M
    start_year: Quoted | None = None
    end_year: Quoted | None = None
    unrestricted: Quoted | None = None


class EvidenceProposal(BaseModel):
    """Proposed evidence types."""

    model_config = _M
    include: ListChange | None = None
    exclude: ListChange | None = None
    unrestricted: Quoted | None = None


class PlacesProposal(BaseModel):
    """Proposed places and languages."""

    model_config = _M
    regions: ListChange | None = None
    languages: ListChange | None = None
    any_region: Quoted | None = None
    any_language: Quoted | None = None


class ResourcesProposal(BaseModel):
    """Proposed screeners, deadline and goal."""

    model_config = _M
    screeners: Quoted | None = None
    deadline_weeks: Quoted | None = None
    goal: Quoted | None = None


class PastedPaper(SeedPaper):
    """A paper pasted into the message, located by its verbatim opening and closing words."""

    opening: str
    closing: str


class Reply(BaseModel):
    """The person's answer to a read-back."""

    model_config = _M
    answer: Literal["yes", "no", "none"]
    quote: str


class OptionChoice(BaseModel):
    """A lettered option the person picked."""

    model_config = _M
    slot: str
    letter: str
    quote: str


class Delegation(BaseModel):
    """A slot the person handed to the agent ("you pick")."""

    model_config = _M
    slot: str
    quote: str


class Proposal(BaseModel):
    """What the extractor proposes from one message: changes only, each with the person's words."""

    model_config = _M
    entry_mode: EntryMode | None = None
    purpose: Quoted | None = None
    subject_context: Quoted | None = None
    focus_intervention: Quoted | None = None
    comparison_baseline: Quoted | None = None
    outcomes_extraction: ListChange | None = None
    near_misses: ListChange | None = None
    date_range: DatesProposal | None = None
    evidence_types: EvidenceProposal | None = None
    geography_language: PlacesProposal | None = None
    resources: ResourcesProposal | None = None
    seed_papers: list[PastedPaper] = Field(default_factory=list)
    readback_response: Reply | None = None
    option_choice: OptionChoice | None = None
    delegated: list[Delegation] = Field(default_factory=list)


class Update(BaseModel):
    """The new state and a plain note for each proposed value that was dropped."""

    state: InterviewState
    dropped: list[str] = Field(default_factory=list)


class _Turn:
    """One application of a proposal: the person's own words, the pasted papers and the notes."""

    def __init__(self, state: InterviewState, own: str, papers: list[str], today: date) -> None:
        self.s, self.own, self.papers, self.today = state, own, papers, today
        self.dropped: list[str] = []
        self.touched: set[str] = set()
        self.quotes: list[str] = []
        """Quotes behind the protected slot being applied."""
        self.unlocated = False
        """A pasted paper could not be located, so paper text may be in ``own``."""
        self.delegated_now: set[str] = set()
        """Slots this message handed to the agent: an answer in it does not undo that."""

    def delegate(self, slot: str) -> None:
        """Record that the person handed ``slot`` to the agent in this message."""
        self.delegated_now.add(slot)
        if slot not in self.s.delegated:
            self.s.delegated.append(slot)

    def answered(self, name: str) -> None:
        """The person gave ``name`` themselves: a delegation from an earlier message ends, once
        the slot has every part it needs."""
        if (
            name in self.s.delegated
            and name not in self.delegated_now
            and not missing_parts(self.s, name)
        ):
            self.s.delegated.remove(name)

    def said(self, q: Quoted, slot: str) -> bool:
        """The quote is the person's own and does not hand the choice over."""
        if q.source != "user" or not g.contains(self.own, q.quote) or not _at(self.own, q.quote):
            self.dropped.append(f"{slot}: {q.value!r} is not in the person's own words")
            return False
        if g.delegates(self.own, q.quote):
            self.dropped.append(f"{slot}: {q.value!r} was handed to the agent, not chosen")
            self.delegate(slot)
            return False
        return True

    def grounded(self, q: Quoted, slot: str, ok: bool) -> bool:
        """Drop a protected value whose quote does not hold it."""
        if not ok:
            self.dropped.append(f"{slot}: {q.value!r} is not in the quote {q.quote!r}")
        return ok

    def confirm(self, name: str, before: dict[str, object], quotes: list[str]) -> None:
        """Mark a protected slot confirmed from the person's words."""
        slot = self.s.slot(name)
        if slot.status == "confirmed" and slot.value_fields() != before:
            self.s.gates_due = True
        slot.status, slot.source = "confirmed", "user"
        slot.evidence.extend(q for q in quotes if q not in slot.evidence)
        self.touched.add(name)
        self.answered(name)


def _edit(items: list[str], change: ListChange, values: list[str]) -> list[str]:
    if change.mode == "replace":
        return values
    if change.mode == "remove":
        gone = {g.normalise(v) for v in values}
        return [i for i in items if g.normalise(i) not in gone]
    return items + [v for v in values if g.normalise(v) not in {g.normalise(i) for i in items}]


_NEGATED_BEFORE = re.compile(r"\b(no|not|without|excluding|except|never|nor|non)[\s-]*$")


def _negated(t: _Turn, q: Quoted, name: str) -> bool:
    """An item the person ruled out ("No US studies"): a negation stands just before its quote."""
    m = _at(t.own, q.quote)
    if m and _NEGATED_BEFORE.search(g.normalise(t.own)[: m.start()]):
        t.dropped.append(f"{name}: {q.value!r} is ruled out in {q.quote!r}, not included")
        return True
    return False


def _list_part(
    t: _Turn, name: str, items: list[str], change: ListChange | None, negative: bool = False
) -> list[str]:
    """Apply a protected list change, keeping only items whose words are in their own quote. On
    a list of things to include (``negative`` false) an added item the person negated is refused."""
    if change is None:
        return items
    kept = [
        q
        for q in change.items
        if t.said(q, name)
        and t.grounded(q, name, g.words_in_quote(str(q.value), q.quote))
        and (negative or change.mode == "remove" or not _negated(t, q, name))
    ]
    if not kept:
        return items
    t.quotes.extend(q.quote for q in kept)
    return _edit(items, change, [str(q.value) for q in kept])


def _flag(t: _Turn, name: str, q: Quoted | None, dimension: g.Dimension) -> bool:
    """A "no limit" answer, taken only when the person's sentence says so from the quote on, so a
    short quote ("Any country") cannot hide a limit after it ("except China")."""
    if q is None or not bool(q.value) or not t.said(q, name):
        return False
    m = _at(t.own, q.quote)
    rest = g.normalise(t.own)[m.start() :] if m else ""
    rest = re.split(r"(?<=[.;!?])\s", rest, maxsplit=1)[0]  # the sentence, from the quote on
    if t.grounded(q, name, bool(m) and g.says_no_limit(rest, dimension)):
        t.quotes.append(q.quote)
        return True
    return False


def _dates(t: _Turn, p: DatesProposal) -> None:
    s = t.s.date_range
    before, t.quotes = s.value_fields(), []
    if _flag(t, "date_range", p.unrestricted, "years"):
        s.unrestricted, s.start_year, s.end_year = True, None, None
    kept: dict[str, str] = {}
    for field, q in (("start_year", p.start_year), ("end_year", p.end_year)):
        if q is None or not t.said(q, "date_range"):
            continue
        back = g.last_years(q.quote) if field == "start_year" else None
        year = t.today.year - back if back is not None else q.value
        if t.grounded(q, "date_range", back is not None or _int(year) in g.years_in(q.quote)):
            setattr(s, field, _int(year))
            s.unrestricted = False
            kept[field] = q.quote
            t.quotes.append(q.quote)
    if s.start_year is not None and s.end_year is not None and s.start_year > s.end_year:
        if len(kept) == 1:  # the older year the new one passes no longer holds
            old = "end_year" if "start_year" in kept else "start_year"
            t.dropped.append(f"date_range: the earlier {old.replace('_', ' ')} no longer holds")
            setattr(s, old, None)
        else:
            t.dropped.append(f"date_range: {s.start_year} to {s.end_year} runs backwards")
            s.start_year, s.end_year = _int(before["start_year"]), _int(before["end_year"])
            s.unrestricted = bool(before["unrestricted"])
            t.quotes = []  # the message contradicts itself: nothing from it is confirmed
    if t.quotes:
        t.confirm("date_range", before, t.quotes)


def _evidence(t: _Turn, p: EvidenceProposal) -> None:
    s = t.s.evidence_types
    before, t.quotes = s.value_fields(), []
    if _flag(t, "evidence_types", p.unrestricted, "evidence"):
        s.unrestricted, s.include = True, []  # "any type" replaces an earlier list, as for places
    include = _list_part(t, "evidence_types", s.include, p.include)
    if include != s.include:  # only a kept include item narrows it again
        s.include, s.unrestricted = include, s.unrestricted and not include
    s.exclude = _list_part(t, "evidence_types", s.exclude, p.exclude, negative=True)
    if t.quotes:
        t.confirm("evidence_types", before, t.quotes)


def _places(t: _Turn, p: PlacesProposal) -> None:
    s = t.s.geography_language
    before, t.quotes = s.value_fields(), []
    if _flag(t, "geography_language", p.any_region, "places"):
        s.any_region, s.regions = True, []
    if _flag(t, "geography_language", p.any_language, "languages"):
        s.any_language, s.languages = True, []
    regions = _list_part(t, "geography_language", s.regions, p.regions)
    languages = _list_part(t, "geography_language", s.languages, p.languages)
    if regions != s.regions:
        s.regions, s.any_region = regions, False
    if languages != s.languages:
        s.languages, s.any_language = languages, False
    if t.quotes:
        t.confirm("geography_language", before, t.quotes)


def _resources(t: _Turn, p: ResourcesProposal) -> None:
    s, quotes = t.s.resources, []
    before = s.value_fields()
    if p.screeners and t.said(p.screeners, "resources"):
        n = g.screeners_in(p.screeners.quote)
        if t.grounded(p.screeners, "resources", n is not None and n == _int(p.screeners.value)):
            s.screeners = n
            quotes.append(p.screeners.quote)
    if p.deadline_weeks and t.said(p.deadline_weeks, "resources"):
        weeks = g.weeks_in(p.deadline_weeks.quote)
        if t.grounded(p.deadline_weeks, "resources", weeks is not None):
            s.deadline_weeks = weeks
            quotes.append(p.deadline_weeks.quote)
    if p.goal and t.said(p.goal, "resources"):
        s.goal = str(p.goal.value)
        quotes.append(p.goal.quote)
    if quotes:
        t.confirm("resources", before, quotes)


def _int(value: object) -> int | None:
    try:
        return int(str(value))
    except ValueError:
        return None


def _taken(t: _Turn, q: Quoted, name: str, confirmed: bool) -> str | None:
    """Where an unprotected value comes from ("user" or "seed_paper"), or ``None`` when it is not
    taken: a seed-paper value must be in a pasted paper and never touches a confirmed slot."""
    if confirmed and (q.source == "seed_paper" or t.unlocated):
        t.dropped.append(f"{name}: {q.value!r} would replace a confirmed value without the person")
        return None
    if q.source == "seed_paper":
        if not any(g.contains(p, q.quote) for p in t.papers):
            t.dropped.append(f"{name}: {q.value!r} is not in the pasted papers")
            return None
        return "seed_paper"
    return "user" if t.said(q, name) else None


def _settle(
    t: _Turn,
    name: str,
    before: Slot,
    sources: list[str],
    quotes: list[str],
    first: bool,
    older_unconfirmed: bool = False,
) -> None:
    """Status, source and evidence of an unprotected slot, worked out once from every value this
    message kept. Any seed-paper value, a first turn, or older unconfirmed items that remain leave
    it unconfirmed; a confirmed slot is never downgraded; ``gates_due`` only when a confirmed
    value changed."""
    slot = t.s.slot(name)
    from_paper = "seed_paper" in sources
    if before.status == "confirmed" and not from_paper:
        status = "confirmed"
    elif from_paper or first or (before.status == "inferred_unconfirmed" and older_unconfirmed):
        status = "inferred_unconfirmed"
    else:
        status = "confirmed"
    slot.status = status  # type: ignore[assignment]
    slot.source = "seed_paper" if from_paper else "user"
    slot.evidence.extend(q for q in quotes if q not in slot.evidence)
    if before.status == "confirmed" and slot.value_fields() != before.value_fields():
        t.s.gates_due = True
    t.touched.add(name)
    if not from_paper:
        t.answered(name)


def _unprotected(t: _Turn, p: Proposal, first: bool) -> None:
    for name in TEXT_SLOTS:
        q = getattr(p, name)
        slot = t.s.slot(name)
        assert isinstance(slot, TextSlot)
        if q is None:
            continue
        if name == "purpose" and q.value not in PURPOSES:
            t.dropped.append(f"purpose: {q.value!r} is not one of {', '.join(PURPOSES)}")
            continue
        text_before = slot.model_copy(deep=True)
        source = _taken(t, q, name, text_before.status == "confirmed")
        if source is not None:
            slot.value = str(q.value)
            _settle(t, name, text_before, [source], [q.quote], first)
    for name in LIST_SLOTS:
        change: ListChange | None = getattr(p, name)
        lslot = t.s.slot(name)
        assert isinstance(lslot, ListSlot)
        if change is None:
            continue
        list_before = lslot.model_copy(deep=True)
        kept = [
            (q, src)
            for q in change.items
            if (src := _taken(t, q, name, list_before.status == "confirmed"))
        ]
        if not kept:
            continue
        lslot.value = _edit(lslot.value, change, [str(q.value) for q, _ in kept])
        old_left = change.mode != "replace" and any(
            g.normalise(v) in {g.normalise(o) for o in list_before.value} for v in lslot.value
        )
        sources, quotes = [src for _, src in kept], [q.quote for q, _ in kept]
        _settle(t, name, list_before, sources, quotes, first, older_unconfirmed=old_left)


def _readback(t: _Turn, reply: Reply | None, shown: dict[str, dict[str, object]]) -> None:
    """A yes confirms only what was on screen; a no clears it (corrections are applied after)."""
    if reply is None or reply.answer == "none" or not shown or not g.contains(t.own, reply.quote):
        return
    for name, value in shown.items():
        slot = t.s.slot(name)
        if slot.status != "inferred_unconfirmed" or slot.value_fields() != value:
            continue
        if reply.answer == "yes" and g.affirms(t.own):
            slot.status = "confirmed"
            slot.evidence.append(reply.quote)
        elif reply.answer == "no" and g.denies(t.own):
            setattr(t.s, name, type(slot)())


def _at(own: str, quote: str) -> re.Match[str] | None:
    """Where ``quote`` starts in ``own`` as a whole word ("2 weeks" is not inside "12 weeks")."""
    q = g.normalise(quote).strip(" .,;:!?\"'")
    if not q:
        return None
    return re.search(rf"(?<![a-z0-9]){re.escape(q)}", g.normalise(own))


def _clause(own: str, m: re.Match[str]) -> tuple[str, bool]:
    """The clause of ``own`` around match ``m`` and whether it ends in a question mark."""
    text = g.normalise(own)
    start = max((b.end() for b in re.finditer(r"[.;!?]\s*", text[: m.start()])), default=0)
    stop = re.search(r"[.;!?]", text[m.start() :])
    end = m.start() + stop.start() if stop else len(text)
    return text[start:end].strip(" ,"), text[end : end + 1] == "?"


_FILLER = re.compile(
    r"\b(please|option|i'?ll take|i choose|i pick|let'?s go with|go with|the|ok|okay|thanks|"
    r"answer|choice)\b"
)


def _bare_letter(quote: str) -> str | None:
    """The letter a reply names when it is only a letter with filler ("b", "(b)", "option b
    please"); ``None`` for a letter inside other words ("a few years")."""
    rest = _FILLER.sub(" ", quote)
    rest = re.sub(r"[\s().,;:!\"']+", " ", rest).strip()
    return rest if re.fullmatch(r"[a-z]", rest) else None


def _option(t: _Turn, choice: OptionChoice | None, offered: list[str]) -> None:
    """A lettered choice counts only for a slot whose options were shown in the last message."""
    if choice is None:
        return
    options = OPTIONS.get(choice.slot, {})
    letter = choice.letter.strip().lower().strip("()")
    if choice.slot not in offered or letter not in options:
        t.dropped.append(f"{choice.slot}: option {choice.letter!r} was not offered")
        return
    m = _at(t.own, choice.quote)
    if m is None or not re.match(r"(?![a-z0-9])", g.normalise(t.own)[m.end() :]):
        t.dropped.append(f"{choice.slot}: option {choice.letter!r} is not in the person's words")
        return
    if g.delegates(t.own, choice.quote):  # "you pick" is never a choice, even beside a letter
        t.dropped.append(f"{choice.slot}: option {choice.letter!r} was handed to the agent")
        t.delegate(choice.slot)
        return
    clause, asks = _clause(t.own, m)  # the person's clause, not the extractor's short quote
    text = g.normalise(options[letter][0])
    by_words = g.words_in_quote(options[letter][0], clause)
    rest = clause.replace(text, " ") if by_words else clause  # "No limit on years" is option (a)
    if asks or g.NEGATION.search(rest):  # "not b", "what does b mean?"
        t.dropped.append(f"{choice.slot}: {clause!r} does not choose an option")
        return
    if not (_bare_letter(clause) == letter or by_words):
        t.dropped.append(f"{choice.slot}: the words {clause!r} do not choose ({letter})")
        return
    values = dict(options[letter][1])
    if not values:
        return  # "a year you name": the router asks for it
    slot = t.s.slot(choice.slot)
    before = slot.value_fields()
    if "last_years" in values:
        values = {"start_year": t.today.year - int(values.pop("last_years"))}
    # the option replaces the slot's value whole, so nothing chosen earlier lingers beside it
    setattr(t.s, choice.slot, type(slot)(status=slot.status, evidence=slot.evidence, **values))
    t.confirm(choice.slot, before, [choice.quote])


def apply(state: InterviewState, proposal: Proposal, message: str, *, today: date) -> Update:
    """Apply one message's proposal to ``state`` and return the new state (``state`` is untouched).

    ``today`` is the date "the last N years" counts back from.
    """
    new = state.model_copy(deep=True)
    new.turn += 1
    first = new.turn == 1
    masked = g.mask_papers(message, ((p.opening, p.closing) for p in proposal.seed_papers))
    t = _Turn(new, masked.own, masked.papers, today)
    own = masked.own
    if masked.unmatched:  # paper text may still be in "own": no protected value from this message
        t.dropped.append("a pasted paper could not be located; protected values were not taken")
        t.unlocated = True
        proposal = proposal.model_copy(
            update={
                "option_choice": None,
                "date_range": None,
                "evidence_types": None,
                "geography_language": None,
                "resources": None,
            }
        )
    if first and proposal.entry_mode:
        new.entry_mode = proposal.entry_mode
    new.seed_papers.extend(
        SeedPaper(**p.model_dump(exclude={"opening", "closing"})) for p in proposal.seed_papers
    )
    for d in proposal.delegated:
        if d.slot in SLOTS and g.contains(own, d.quote) and g.delegates(own, d.quote):
            t.delegate(d.slot)  # counts for this message even when already recorded
    _readback(t, proposal.readback_response, state.shown_for_confirmation)
    _option(t, proposal.option_choice, state.options_offered)
    _unprotected(t, proposal, first or bool(masked.unmatched))  # paper text may be "own"
    if proposal.date_range:
        _dates(t, proposal.date_range)
    if proposal.evidence_types:
        _evidence(t, proposal.evidence_types)
    if proposal.geography_language:
        _places(t, proposal.geography_language)
    if proposal.resources:
        _resources(t, proposal.resources)
    new.shown_for_confirmation, new.options_offered = {}, []
    return Update(state=new, dropped=t.dropped)
