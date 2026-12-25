"""Papers done and papers left for a stage, counted from the log (H13-3, SPEC §7).

One :class:`Progress` per checkpoint that works through papers: how many are done and how many
there are. The counts reuse what each stage's own page and gate count (the current decisions,
the final answers, the appraisal runs), so a progress bar cannot disagree with them. A checkpoint
with no per-paper work (the settings, scoping, synthesis) has none.

No count gives away a verdict the person may not see yet (blind screening, H8-4, H8-15, #447). A
paper screened at a checkpoint counts as done there whatever the verdict. But which papers go on
to a later checkpoint is the verdict, so a paper whose title/abstract verdict is hidden is not a
full-text candidate here, as on the full-text page, and review and appraisal have no progress
while screening is open: until the review has moved past its last screening checkpoint (and again
after a go-back to one). Once screening is approved the papers included are no secret, whatever
verdicts of the agent a person never had to decide.

Each count reads its logs whole, so a caller asks for one checkpoint: the one its page shows.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.answers import adopted_questions, final_answers
from literate.core.appraisal import current, included_studies, project_tool
from literate.core.decisions import (
    FILTER,
    fulltext_candidates,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.dual import hidden_verdicts, shown_final_decisions
from literate.core.fulltext import report_states, review_papers
from literate.core.stages import APPRAISAL, CHECKPOINTS, FULLTEXT, stage_of
from literate.core.store_api import Store

REVIEW = "review"
GATHER = "gather"


class Progress(BaseModel):
    """How far a checkpoint's per-paper work has got."""

    model_config = ConfigDict(frozen=True)

    checkpoint: str
    unit: Literal["papers", "studies"]
    done: int
    total: int
    what: str
    """What "done" means here, as a short phrase to show with the numbers ("screened")."""


def stage_progress(store: Store, checkpoint: str) -> Progress | None:
    """The progress of ``checkpoint``, or ``None`` when it has no per-paper work or the review's
    type does not use it.

    - gather (each of its checkpoints): papers whose text was read, of the papers in the library;
    - ``filter``: papers with a current decision by the agent or a person, of the library. A
      verdict withheld in blind screening counts (the paper was screened); the verdict is not
      given;
    - ``filter.fulltext``: reports assessed, of the reports sought less those not retrieved, as
      :func:`~literate.core.fulltext.report_states` works them out (a report of an included study
      is assessed), plus the reports whose verdict is withheld. A paper whose title/abstract
      verdict is hidden is not among the reports sought;
    - ``review``: papers with every question answered, of the papers the review reads;
    - ``appraisal``: studies with a current appraisal, of the included studies.

    ``review`` and ``appraisal`` also give ``None`` while screening is open (the project is at or
    before its last screening checkpoint): their totals are the papers included, which would give
    away verdicts still hidden from the person.
    """
    if checkpoint not in store.settings.checkpoints:
        return None
    if stage_of(checkpoint) == GATHER:
        papers = store.list_papers()
        read = sum(1 for paper in papers if store.read_paper(paper).text_path is not None)
        return _progress(checkpoint, read, len(papers), "text read")
    if checkpoint == FILTER:
        return _screened(store, FILTER, store.list_papers())
    if checkpoint == FULLTEXT:
        return _assessed(store)
    if checkpoint in (REVIEW, APPRAISAL) and _screening_open(store):
        return None
    if checkpoint == REVIEW:
        papers = review_papers(store)
        questions = set(adopted_questions(store))
        final = final_answers(store)
        answered = sum(1 for p in papers if questions and questions <= final.get(p, {}).keys())
        return _progress(checkpoint, answered, len(papers), "answered")
    if checkpoint == APPRAISAL:
        appraised = current(store, project_tool(store))
        studies = included_studies(store)
        done = sum(1 for study in studies if appraised.get(study.study_id))
        return _progress(checkpoint, done, len(studies), "appraised", unit="studies")
    return None


def _screened(store: Store, stage: str, papers: list[str]) -> Progress:
    """Of ``papers``, those the agent or a person has decided at title and abstract."""
    decided = latest_agent_decisions(store, stage).keys() | latest_human_decisions(store, stage)
    done = sum(1 for paper in papers if paper in decided)
    return _progress(stage, done, len(papers), "screened")


def _assessed(store: Store) -> Progress:
    """The full-text reports assessed, of those sought and not marked not retrieved.

    The states are the full-text page's own (:func:`~literate.core.fulltext.report_states` over
    the decisions the person may see), so the bar agrees with its counts; a report whose verdict
    is withheld is assessed too, whatever the verdict."""
    unseen = hidden_verdicts(store, FILTER)  # being a candidate would show the verdict (#447)
    listed = [p for p in fulltext_candidates(store) if p not in unseen]
    _, state, _ = report_states(store, shown_final_decisions(store, FULLTEXT), listed)
    withheld = hidden_verdicts(store, FULLTEXT)
    sought = [p for p in listed if state[p] != "not_retrieved"]
    done = sum(1 for p in sought if state[p] != "undecided" or p in withheld)
    return _progress(FULLTEXT, done, len(sought), "assessed")


def _screening_open(store: Store) -> bool:
    """Whether the project is at or before its last screening checkpoint, so verdicts may still
    be hidden from the person. Not whether any is hidden now: an agent's verdict on a report
    settled by its study, or marked not retrieved, stays without a person's decision after the
    approval, and must not keep the later stages' progress away for good."""
    last = FULLTEXT if FULLTEXT in store.settings.checkpoints else FILTER
    return CHECKPOINTS.index(store.meta.current_stage) <= CHECKPOINTS.index(last)


def _progress(
    checkpoint: str,
    done: int,
    total: int,
    what: str,
    unit: Literal["papers", "studies"] = "papers",
) -> Progress:
    return Progress(checkpoint=checkpoint, unit=unit, done=done, total=total, what=what)
