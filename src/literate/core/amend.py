"""Amending the adopted protocol after scoping is approved (H1-11b).

A person changes the protocol in force at any later stage, with a reason. The edit becomes the next
protocol version and is adopted at once: ``project.yaml`` gets its number, a ``protocol.amended``
event records the old and new versions, the reason and what changed, and the brief shows the new
protocol and the amendment under *Decisions so far*. Records made under the earlier version still
count where what they depend on is unchanged (:mod:`literate.core.versions`).

If the change touches a stage already approved, the review goes back to it (as
:meth:`~literate.core.flow.ProjectFlow.go_back`), so that stage is checked again: changed criteria
go back to ``filter``; a changed question that is ``extract`` before or after the change goes back
to ``review``; a changed ``gap`` question, research question or ``serves`` mapping goes back to
``synthesis`` (H1-9b2). A change to the stage in progress needs no go-back: filter and review's
approval gates refuse a paper without a current decision or answer. A report awaiting sign-off at
``synthesis`` is sent back by any amendment, and synthesis's approval gate refuses a report
submitted before the latest amendment (a run in progress when the amendment landed).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.brief import (
    HEADINGS,
    append_decision,
    initial_brief,
    replace_section,
    review_question_body,
)
from literate.core.decisions import is_person
from literate.core.flow import (
    BRIEF_FAILED,
    BRIEF_UPDATED,
    PROTOCOL_AMENDED,
    PROTOCOL_CHECKPOINT,
    SYNTHESIS,
    ProjectFlow,
)
from literate.core.machine import ApprovalError, TransitionError, require_human
from literate.core.models import Event
from literate.core.protocol import Protocol, protocol_from_yaml, protocol_to_yaml
from literate.core.stages import CHECKPOINTS
from literate.core.store_api import Store

MAX_REASON = 1000

Change = Literal["added", "removed", "changed"]


class AmendError(ValueError):
    """An amendment that cannot be made (no reason, or nothing changed); nothing was written."""


class ItemChange(BaseModel):
    """One criterion or question that an amendment added, removed or changed."""

    model_config = ConfigDict(frozen=True)

    id: str
    change: Change


class ProtocolChanges(BaseModel):
    """What an amendment changed."""

    model_config = ConfigDict(frozen=True)

    review_question: bool = False
    research_questions: tuple[ItemChange, ...] = ()
    """Research questions added, removed or reworded; no record depends on them."""
    criteria: tuple[ItemChange, ...] = ()
    questions: tuple[ItemChange, ...] = ()
    other: bool = False
    """The recommendation, clarifying questions, suggestions, or which research questions a
    question serves changed."""

    @property
    def any(self) -> bool:
        """Whether anything changed at all."""
        return (
            self.review_question
            or bool(self.research_questions or self.criteria or self.questions)
            or self.other
        )


class Amendment(BaseModel):
    """One recorded amendment."""

    model_config = ConfigDict(frozen=True)

    from_version: int
    version: int
    by: str
    reason: str
    changes: ProtocolChanges
    went_back_to: str | None = None
    """The approved checkpoint the review returned to, when the change touched one."""


def _diff(old: dict[str, object], new: dict[str, object]) -> tuple[ItemChange, ...]:
    out = [ItemChange(id=i, change="removed") for i in old if i not in new]
    out += [
        ItemChange(id=i, change="added" if i not in old else "changed")
        for i in new
        if old.get(i) != new[i]
    ]
    # the protocol's own order: inclusion before exclusion; research questions and questions are
    # diffed in lists of their own, so only the number orders them
    order = {"I": 0, "E": 1}
    return tuple(sorted(out, key=lambda c: (order.get(c.id[0], 0), _number(c.id))))


def _number(item_id: str) -> int:
    """The number at the end of an id (``RQ12`` → 12)."""
    found = re.search(r"\d+$", item_id)
    if found is None:
        raise ValueError(f"an id without a number: {item_id!r}")
    return int(found.group())


def protocol_changes(old: Protocol, new: Protocol) -> ProtocolChanges:
    """What differs between ``old`` and ``new``: research questions by id and text, criteria by id
    and text, questions by :attr:`Question.record_key` (the parts answers depend on), and the
    recommendation, clarifying questions, suggestions or a question's ``serves`` as ``other``. A
    question's ``source`` and ``duplicate_of`` are bookkeeping from the merge of a person's list,
    so a change to them alone is no change."""
    research = _diff(
        {r.id: r.text for r in old.research_questions},
        {r.id: r.text for r in new.research_questions},
    )
    criteria = _diff(
        {c.id: c.text for c in (*old.inclusion, *old.exclusion)},
        {c.id: c.text for c in (*new.inclusion, *new.exclusion)},
    )
    questions = _diff(
        {q.id: q.record_key for q in old.questions},
        {q.id: q.record_key for q in new.questions},
    )
    rest = {"recommendation", "clarifying_questions", "suggestions"}
    before = {q.id: q.serves for q in old.questions}
    serves = any(q.id in before and before[q.id] != q.serves for q in new.questions)
    return ProtocolChanges(
        review_question=old.review_question != new.review_question,
        research_questions=research,
        criteria=criteria,
        questions=questions,
        other=serves or old.model_dump(include=rest) != new.model_dump(include=rest),
    )


def _go_back_to(current: str, changes: ProtocolChanges, old: Protocol, new: Protocol) -> str | None:
    """The earliest approved checkpoint the change touches, if the review has passed it.

    Criteria touch ``filter``. A question that is ``extract`` before or after the change touches
    ``review`` (its per-paper answers); one that is ``gap`` on both sides, a research question, or
    which research questions a question serves, touches only ``synthesis``.
    """
    extract = {q.id for q in (*old.questions, *new.questions) if q.kind == "extract"}
    per_paper = [c for c in changes.questions if c.id in extract]
    across = [c for c in changes.questions if c.id not in extract]
    before = {q.id: q.serves for q in old.questions}
    remapped = any(q.id in before and before[q.id] != q.serves for q in new.questions)
    for stage, touched in (
        ("filter", bool(changes.criteria)),
        ("review", bool(per_paper)),
        ("synthesis", bool(across or changes.research_questions or remapped)),
    ):
        if touched and CHECKPOINTS.index(current) > CHECKPOINTS.index(stage):
            return stage
    return None


def amend_protocol(
    flow: ProjectFlow, text: str, reason: str, by: str, base_version: int | None = None
) -> Amendment:
    """Adopt the person's edited protocol ``text`` as the next version, with ``reason``.

    ``base_version`` is the version the amendment was written against (#324): when another is in
    force now, the amendment is refused instead of undoing the newer one; ``None`` checks nothing.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        TransitionError: scoping is not approved yet (edit the draft instead), no protocol is
            adopted, or ``base_version`` is not the version in force.
        AmendError: the reason is blank or too long, or the text changes nothing.
        ProtocolError: the text is not a valid protocol. Nothing is written in any of these cases.
    """
    require_human(by, "amend the protocol")
    if not is_person(by):  # an agent's id is never a person's, as for screening decisions
        raise ApprovalError(f"amend the protocol needs a person's id, got {by!r}")
    store, machine = flow.store, flow.machine
    current = machine.current_checkpoint
    adopted = store.meta.protocol_version
    if CHECKPOINTS.index(current) <= CHECKPOINTS.index(PROTOCOL_CHECKPOINT) or adopted < 1:
        raise TransitionError(
            f"the protocol can be amended once {PROTOCOL_CHECKPOINT} is approved; the project is "
            f"at {current} ({machine.status}): edit the draft instead"
        )
    if base_version is not None and base_version != adopted:
        raise TransitionError(
            f"this amendment was written against protocol v{base_version}, but v{adopted} is in "
            "force now: read the current version and amend that"
        )
    why = " ".join(reason.split())
    if not why:
        raise AmendError("an amendment needs a reason")
    if len(why) > MAX_REASON:
        raise AmendError(f"the reason is longer than {MAX_REASON} characters")
    new = protocol_from_yaml(text)
    old = protocol_from_yaml(store.read_version("protocol", adopted))
    changes = protocol_changes(old, new)
    if not changes.any:
        raise AmendError(f"the amendment changes nothing in protocol v{adopted}")
    back = _go_back_to(current, changes, old, new)
    if back is None and current == SYNTHESIS and machine.status == "awaiting_review":
        back = SYNTHESIS  # the report awaiting sign-off predates the change: send it back
    version = store.write_version("protocol", protocol_to_yaml(new))
    store.update_meta(protocol_version=version)
    amendment = Amendment(
        from_version=adopted,
        version=version,
        by=by,
        reason=why,
        changes=changes,
        went_back_to=back,
    )
    store.append(
        "events",
        Event(
            kind=PROTOCOL_AMENDED,
            stage=current,
            by=by,
            data=amendment.model_dump(mode="json", exclude={"by"}),
        ),
    )
    note = f"Protocol amended (v{adopted} → v{version}): {why}"
    if back == current:
        flow.send_back(back, note, by=by)
    elif back is not None:
        flow.go_back(back, note, by=by)
    _update_brief(store, amendment, new)
    return amendment


def _update_brief(store: Store, amendment: Amendment, protocol: Protocol) -> None:
    """Show the amended protocol in the brief; a failure is recorded, never raised (the amendment
    stands, as an approval does)."""
    try:
        latest = store.read_latest("brief")
        text = latest[1] if latest else initial_brief(store.meta, store.settings)
        text = replace_section(text, HEADINGS[1], review_question_body(amendment.version, protocol))
        line = (
            f"Protocol amended by {amendment.by} (v{amendment.from_version} → "
            f"v{amendment.version}): {amendment.reason}"
        )
        version = store.write_version("brief", append_decision(text, line))
    except Exception as exc:  # recorded, never silent
        store.append(
            "events",
            Event(
                kind=BRIEF_FAILED,
                stage=PROTOCOL_CHECKPOINT,
                by=amendment.by,
                data={"error": f"{type(exc).__name__}: {exc}"},
            ),
        )
        return
    store.append(
        "events",
        Event(
            kind=BRIEF_UPDATED,
            stage=PROTOCOL_CHECKPOINT,
            by=amendment.by,
            data={"version": version, "summary": f"protocol v{amendment.version} amended"},
        ),
    )


def amendments(store: Store) -> list[Amendment]:
    """Every amendment, oldest first."""
    return [
        Amendment(**{**e.data, "by": e.by})
        for e in store.read("events")
        if e.kind == PROTOCOL_AMENDED
    ]
