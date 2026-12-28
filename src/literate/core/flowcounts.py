"""The review's progress from library to report, each count with its paper ids (#965, SPEC §3.9).

``GET /projects/{slug}/flow`` answers :func:`review_flow`: what a researcher sees of the whole
review at once. Every count is worked out by the code its stage's own page or gate uses, so the two
cannot disagree:

- title and abstract: the library, the duplicates removed (PRISMA identification), the papers
  screened (a decision by the agent or a person), excluded and left;
- full text: the reports sought, not retrieved, read (assessed) and left, and the exclusions by
  reason with the reason's text (:func:`~literate.core.fulltext.report_states`);
- the included papers (the final set);
- review: papers answered by the agent, checked by a person, left to answer and left to check;
  "left to check" is the approval gate's own list (:func:`~literate.core.answers.review_open`);
- appraisal: studies judged, confirmed and left to confirm, again the gate's lists
  (:func:`~literate.core.appraisal.appraisal_open`);
- the report: its latest version and where synthesis stands.

No count gives away a verdict the person may not see yet (blind screening), by the rules of
:mod:`literate.core.progress`: a count that would is ``None``, never a smaller number. A paper with
a hidden title/abstract verdict is screened but neither excluded nor sought; the exclusions are
``None`` while a hidden verdict is on a paper still undecided there; the included set, review
and appraisal are ``None`` until screening is approved (while the project is at or before its
last screening checkpoint).

The logs are read once for the whole answer (:class:`ReadOnce`), not once per count.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from literate.core.answers import final_answers, latest_agent_answers, review_open
from literate.core.appraisal import appraisal_open
from literate.core.decisions import (
    FILTER,
    OTHER,
    fulltext_candidates,
    included_papers,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.dual import hidden_verdicts, shown_final_decisions
from literate.core.fulltext import fulltext_exclusions, report_states, review_papers
from literate.core.prisma import identification
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.stages import APPRAISAL, CHECKPOINTS, FULLTEXT
from literate.core.store_api import Store

REVIEW = "review"
SYNTHESIS = "synthesis"


class Ids(BaseModel):
    """A count and the ids it counts (papers, or studies where the unit says so)."""

    model_config = ConfigDict(frozen=True)

    count: int
    ids: list[str]


def _ids(ids: list[str]) -> Ids:
    return Ids(count=len(ids), ids=ids)


class TitleAbstract(BaseModel):
    """Title and abstract screening."""

    model_config = ConfigDict(frozen=True)

    screened: Ids
    """Papers with a current decision by the agent or a person, whatever the verdict (one hidden
    in blind screening included)."""
    excluded: Ids | None
    """``None`` while any verdict here is hidden from the person."""
    left: Ids
    """Library papers no one has screened yet."""


class Exclusion(BaseModel):
    """The reports excluded at full text for one reason."""

    model_config = ConfigDict(frozen=True)

    reason: str
    """The criterion id, or ``other``."""
    text: str
    """The criterion's text, or "Other reason"."""
    count: int
    ids: list[str]


class FullText(BaseModel):
    """Full-text screening (reports)."""

    model_config = ConfigDict(frozen=True)

    sought: Ids
    """Reports sought: title/abstract include or unsure, less any whose verdict is hidden."""
    not_retrieved: Ids
    read: Ids
    """Reports assessed (decided, or of an included study), plus those whose verdict is
    hidden: read, whatever the verdict. A report not retrieved is never read."""
    excluded: list[Exclusion] | None
    """By reason, in protocol order; ``None`` while a hidden verdict is on a report still
    undecided (one on a report its study settled, or not retrieved, gives nothing away)."""
    left: Ids
    """Reports sought, retrieved or awaiting retrieval, with no decision yet."""


class Review(BaseModel):
    """The review (data extraction) of the included papers."""

    model_config = ConfigDict(frozen=True)

    papers: int
    """The papers the review reads."""
    answered: Ids
    """Papers the agent has answered every question of."""
    checked: Ids
    """Papers whose every answer is a person's (given or checked)."""
    left_to_answer: Ids
    """Papers without a final answer to every question (the gate's first list)."""
    left_to_check: Ids
    """Papers a person must still check before approval: the gate's calibration and checks."""
    checks: Literal["all", "spot"]
    """``all``: every agent answer needs a person's check, so checked and left to check add up
    to the answered papers once all is checked. ``spot``: a person checks the calibration sample
    and failed quotes only, so checked and left to check do not add up to the total."""


class Appraisal(BaseModel):
    """Risk-of-bias appraisal of the included studies (study ids)."""

    model_config = ConfigDict(frozen=True)

    studies: int
    judged: Ids
    """Studies the agent has appraised."""
    confirmed: Ids
    """Judged studies with nothing left for a person."""
    left_to_confirm: Ids
    """Judged studies with a judgement to confirm, an item to judge, or a run that is stuck."""
    not_judged: Ids
    """Included studies not appraised yet."""


class Report(BaseModel):
    """The synthesis report."""

    model_config = ConfigDict(frozen=True)

    version: int | None
    """The latest report version; ``None`` before the first."""
    state: Literal["not_started", "drafting", "awaiting_review", "failed", "signed_off"]


class ReviewFlow(BaseModel):
    """Body of ``GET /projects/{slug}/flow``. A stage the review type does not use is ``None``."""

    model_config = ConfigDict(frozen=True)

    library: Ids
    duplicates_removed: int
    title_abstract: TitleAbstract
    full_text: FullText | None
    included: Ids | None
    """The final set; ``None`` until screening is approved."""
    review: Review | None
    """``None`` until screening is approved, or without an adopted protocol."""
    appraisal: Appraisal | None
    """``None`` without appraisal in the review type, or until screening is approved."""
    report: Report


class ReadOnce:
    """A store whose reads are each made once: the counts read the same logs many times. Only
    for reading; it must not outlive one answer."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._cache: dict[tuple[Any, ...], Any] = {}

    def _once(self, key: tuple[Any, ...], read: Any) -> Any:
        if key not in self._cache:
            self._cache[key] = read()
        return self._cache[key]

    def read(self, name: str) -> Any:
        """The log ``name``, read once (each caller gets its own list)."""
        log: Any = name  # one of the store's log names, as its callers pass
        return list(self._once(("read", name), lambda: self._store.read(log)))

    def list_papers(self) -> Any:
        """The library's paper ids, read once."""
        return self._once(("papers",), self._store.list_papers)

    def read_paper(self, paper_id: str) -> Any:
        """One paper, read once."""
        return self._once(("paper", paper_id), lambda: self._store.read_paper(paper_id))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


def review_flow(store: Store) -> ReviewFlow:
    """The review's progress, read from ``store`` once (see the module doc)."""
    once: Store = ReadOnce(store)  # type: ignore[assignment]
    library = once.list_papers()
    screening_open = _screening_open(once)
    hidden = hidden_verdicts(once, FILTER)
    decided = latest_agent_decisions(once, FILTER).keys() | latest_human_decisions(once, FILTER)
    shown = shown_final_decisions(once, FILTER)
    title_abstract = TitleAbstract(
        screened=_ids([p for p in library if p in decided]),
        excluded=None
        if hidden
        else _ids([p for p in library if p in shown and shown[p].decision.decision == "exclude"]),
        left=_ids([p for p in library if p not in decided]),
    )
    protocol = _protocol(once)
    checkpoints = once.settings.checkpoints
    return ReviewFlow(
        library=_ids(list(library)),
        duplicates_removed=identification(once).duplicates_removed,
        title_abstract=title_abstract,
        full_text=_full_text(once, hidden, protocol) if FULLTEXT in checkpoints else None,
        included=None if screening_open else _ids(included_papers(once)),
        review=None
        if screening_open or protocol is None or REVIEW not in checkpoints
        else _review(once, protocol),
        appraisal=None
        if screening_open or APPRAISAL not in checkpoints or once.settings.appraisal_tool is None
        else _appraisal(once),
        report=_report(once),
    )


def _full_text(store: Store, hidden_at_ta: set[str], protocol: Protocol | None) -> FullText:
    listed = [p for p in fulltext_candidates(store) if p not in hidden_at_ta]  # #447
    shown = shown_final_decisions(store, FULLTEXT)
    _, state, _ = report_states(store, shown, listed)
    # a hidden verdict on a report settled otherwise (by its study, or not retrieved) cannot
    # change the exclusions: only one still undecided would be given away (#971 R1-2)
    withheld = {p for p in hidden_verdicts(store, FULLTEXT) if state.get(p) != "not_retrieved"}
    excluded: list[Exclusion] | None = None
    if not any(state[p] == "undecided" for p in listed if p in withheld):
        texts = (
            {}
            if protocol is None
            else {c.id: c.text for c in (*protocol.inclusion, *protocol.exclusion)}
        )
        order = [*texts, OTHER]
        by_reason: dict[str, list[str]] = {}
        for decision in fulltext_exclusions(store, shown, listed):
            by_reason.setdefault(decision.criterion, []).append(decision.paper_id)
        excluded = [
            Exclusion(
                reason=reason,
                text=texts.get(reason, "Other reason"),
                count=len(ids),
                ids=ids,
            )
            for reason, ids in sorted(
                by_reason.items(),
                key=lambda kv: (order.index(kv[0]) if kv[0] in order else len(order), kv[0]),
            )
        ]
    return FullText(
        sought=_ids(listed),
        not_retrieved=_ids([p for p in listed if state[p] == "not_retrieved"]),
        read=_ids(
            [p for p in listed if state[p] not in ("not_retrieved", "undecided") or p in withheld]
        ),
        excluded=excluded,
        left=_ids([p for p in listed if state[p] == "undecided" and p not in withheld]),
    )


def _review(store: Store, protocol: Protocol) -> Review:
    papers = review_papers(store)
    wanted = {q.id for q in protocol.extract_questions}
    agent = latest_agent_answers(store)
    final = final_answers(store)
    blocked = review_open(store)
    checked = [
        p
        for p in papers
        if wanted
        and wanted <= final.get(p, {}).keys()
        and all(item.source != "agent" for item in final[p].values())
    ]
    return Review(
        papers=len(papers),
        answered=_ids([p for p in papers if wanted and wanted <= agent.get(p, {}).keys()]),
        checked=_ids(checked),
        left_to_answer=_ids(list(blocked.unanswered)),
        left_to_check=_ids(blocked.papers_to_check()),
        checks="all" if store.settings.checks.mode == "all" else "spot",
    )


def _appraisal(store: Store) -> Appraisal:
    blocked = appraisal_open(store)
    left = blocked.studies_to_confirm()
    return Appraisal(
        studies=len(blocked.included),
        judged=_ids(list(blocked.appraised)),
        confirmed=_ids([s for s in blocked.appraised if s not in left]),
        left_to_confirm=_ids(left),
        not_judged=_ids([s for s in blocked.included if s not in blocked.appraised]),
    )


def _report(store: Store) -> Report:
    latest = store.read_latest("report")
    version = latest[0] if latest else None
    stage, status = store.meta.current_stage, store.meta.stage_status
    if stage == "done":
        return Report(version=version, state="signed_off")
    if stage != SYNTHESIS or status not in ("drafting", "awaiting_review", "failed"):
        return Report(version=version, state="not_started")
    return Report(version=version, state=status)  # type: ignore[arg-type]


def _protocol(store: Store) -> Protocol | None:
    version = store.meta.protocol_version
    if version < 1:
        return None
    return protocol_from_yaml(store.read_version("protocol", version))


def _screening_open(store: Store) -> bool:
    """As :func:`literate.core.progress._screening_open`: at or before the last screening
    checkpoint, verdicts may still be hidden from the person."""
    last = FULLTEXT if FULLTEXT in store.settings.checkpoints else FILTER
    return CHECKPOINTS.index(store.meta.current_stage) <= CHECKPOINTS.index(last)
