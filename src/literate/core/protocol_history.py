"""The protocol's versions and what each stage did under each (H13-7, SPEC §7).

Every record of a review is made under a protocol version (design rule 3). This module reads the
log back by version: how each version came about (drafted by the agent, written or edited by a
person, adopted, amended), how many records each stage made under it, and whether those records
still count under the version in force (the carry-over rule, H1-11a,
:mod:`literate.core.versions`).

It counts records made, by stage and by who made them; it gives no decision's value, so nothing
hidden in blind screening can be read from it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.amend import Amendment, amendments
from literate.core.decisions import FILTER, is_person
from literate.core.flow import PROTOCOL_ADOPTED, PROTOCOL_AMENDED, PROTOCOL_EDITED
from literate.core.models import Event
from literate.core.protocol import ProtocolError, protocol_from_yaml
from literate.core.stages import FULLTEXT
from literate.core.store_api import Store
from literate.core.versions import adopted_versions, question_versions, screening_versions

SCOPING = "scoping"
SUBMITTED = "stage.submit"
COUNTED_RUNS = ("full", "import", "references", "citations")
"""Search runs that count as a search made; a query agent's pilot count is not one."""


class Act(BaseModel):
    """Who did something to a version, and when."""

    model_config = ConfigDict(frozen=True)

    by: str | None
    time: datetime


class Split(BaseModel):
    """Records made under a version at one stage, the agent's and people's apart."""

    model_config = ConfigDict(frozen=True)

    agent: int = 0
    people: int = 0


class Records(BaseModel):
    """What each stage recorded under one protocol version."""

    model_config = ConfigDict(frozen=True)

    searches: int = 0
    """Search runs that ran (status ``ok``): database searches, imports, citation lookups. A
    pilot count, and a run skipped or failed, is not one."""
    screening: Split = Split()
    """Decisions at title and abstract (``filter``)."""
    fulltext: Split = Split()
    """Decisions at full text (``filter.fulltext``)."""
    answers: Split = Split()
    appraisals: Split = Split()


class CountsNow(BaseModel):
    """Whether a version's records still count under the version in force (H1-11a)."""

    model_config = ConfigDict(frozen=True)

    screening: bool
    """Its criteria are the ones in force, so its screening decisions stand."""
    answers: Literal["all", "some", "none"]
    """How many of its extract questions are unchanged in the version in force. An answer carries
    over question by question (:func:`~literate.core.versions.question_versions`), so amending
    one question leaves the answers to the others standing. ``all`` also when the version has no
    extract question (there is no answer to lose)."""
    questions: tuple[str, ...] = ()
    """The ids of its extract questions whose answers still count, in its own order."""


class VersionHistory(BaseModel):
    """One protocol version: how it came about and what was done under it."""

    model_config = ConfigDict(frozen=True)

    version: int
    time: datetime | None
    """When the version was written; ``None`` if the store cannot say."""
    in_force: bool
    adopted: bool
    """It is, or once was, the protocol the review ran under."""
    drafted: Act | None = None
    """The scoping agent submitted it as its draft."""
    edited: Act | None = None
    """A person wrote it: an edit of the draft before it, or (``written``) a protocol of their
    own with no draft."""
    written: bool = False
    adopted_by: Act | None = None
    """The person who approved scoping with this version."""
    amendment: Amendment | None = None
    """The amendment that made this version, after scoping was approved."""
    amended: Act | None = None
    records: Records = Records()
    counts_now: CountsNow | None = None
    """``None`` for a version never adopted: no record was made under it."""


def protocol_history(store: Store) -> list[VersionHistory]:
    """Every protocol version of the project, oldest first, with its history and its records."""
    events = store.read("events")
    adopted = set(adopted_versions(store))
    in_force = store.meta.protocol_version
    screening, standing = screening_versions(store), question_versions(store)
    amended = {a.version: a for a in amendments(store)}
    records = _records(store)
    history = []
    for version in store.list_versions("protocol"):
        info = store.version_info("protocol", version)
        edit = _last(events, PROTOCOL_EDITED, version)
        history.append(
            VersionHistory(
                version=version,
                time=info.modified if info is not None else None,
                in_force=version == in_force,
                adopted=version in adopted,
                drafted=_act(_draft(events, version)),
                edited=_act(edit),
                written=bool(edit is not None and edit.data.get("written")),
                adopted_by=_act(_last(events, PROTOCOL_ADOPTED, version)),
                amendment=amended.get(version),
                amended=_act(_last(events, PROTOCOL_AMENDED, version)),
                records=records.get(version, Records()),
                counts_now=_counts_now(store, version, version in screening, standing)
                if version in adopted
                else None,
            )
        )
    return history


def _counts_now(
    store: Store, version: int, screening: bool, standing: dict[str, frozenset[int]]
) -> CountsNow:
    """Whether ``version``'s screening decisions stand, and which of its extract questions are
    the same in the version in force (``standing``: per question of that version, the adopted
    versions holding it unchanged). A version whose text cannot be read has no question known to
    stand."""
    try:
        own = [
            q.id
            for q in protocol_from_yaml(store.read_version("protocol", version)).extract_questions
        ]
    except ProtocolError:
        return CountsNow(screening=screening, answers="none")
    kept = tuple(q for q in own if version in standing.get(q, ()))
    answers: Literal["all", "some", "none"] = (
        "all" if len(kept) == len(own) else "some" if kept else "none"
    )
    return CountsNow(screening=screening, answers=answers, questions=kept)


def _act(event: Event | None) -> Act | None:
    return None if event is None else Act(by=event.by, time=event.time)


def _last(events: list[Event], kind: str, version: int) -> Event | None:
    """The newest ``kind`` event about ``version``."""
    found = [e for e in events if e.kind == kind and e.data.get("version") == version]
    return found[-1] if found else None


def _draft(events: list[Event], version: int) -> Event | None:
    """The scoping agent's submission of ``version``: its ``stage.submit`` summary names it."""
    start = f"protocol v{version}:"
    found = [
        e
        for e in events
        if e.kind == SUBMITTED
        and e.stage == SCOPING
        and str(e.data.get("summary", "")).startswith(start)
    ]
    return found[-1] if found else None


def _split(makers: list[str | None]) -> Split:
    people = sum(1 for by in makers if by is not None and is_person(by))
    return Split(agent=len(makers) - people, people=people)


def _records(store: Store) -> dict[int, Records]:
    """Per protocol version, the records made under it, from one read of each log."""
    decisions = store.read("decisions")
    answers = store.read("answers")
    appraisals = store.read("appraisals")
    runs = [store.read_search_run(run_id) for run_id in store.list_search_runs()]
    versions = (
        {d.protocol_version for d in decisions}
        | {a.protocol_version for a in answers}
        | {a.protocol_version for a in appraisals}
        | {r.protocol_version for r in runs}
    )
    out: dict[int, Records] = {}
    for version in versions:
        made = [d for d in decisions if d.protocol_version == version]
        out[version] = Records(
            searches=sum(
                1
                for r in runs
                if r.protocol_version == version and r.kind in COUNTED_RUNS and r.status == "ok"
            ),
            screening=_split([d.by for d in made if d.stage == FILTER]),
            fulltext=_split([d.by for d in made if d.stage == FULLTEXT]),
            answers=_split([a.by for a in answers if a.protocol_version == version]),
            appraisals=_split([a.by for a in appraisals if a.protocol_version == version]),
        )
    return out
