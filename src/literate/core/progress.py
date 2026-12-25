"""Papers done and papers left for a stage, counted from the log (H13-3, SPEC §7).

One :class:`Progress` per checkpoint that works through papers: how many are done and how many
there are. The counts reuse what each stage's own page and gate count (the current decisions,
the final answers, the appraisal runs), so a progress bar cannot disagree with them. A checkpoint
with no per-paper work (the settings, scoping, synthesis) has none.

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
    not_retrieved,
)
from literate.core.fulltext import review_papers
from literate.core.stages import APPRAISAL, FULLTEXT, stage_of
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
    - ``filter.fulltext``: reports with a current decision, of the reports sought less those not
      retrieved;
    - ``review``: papers with every question answered, of the papers the review reads;
    - ``appraisal``: studies with a current appraisal, of the included studies.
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
        gone = not_retrieved(store)
        return _screened(store, FULLTEXT, [p for p in fulltext_candidates(store) if p not in gone])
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
    """Of ``papers``, those the agent or a person has decided at screening checkpoint ``stage``."""
    decided = latest_agent_decisions(store, stage).keys() | latest_human_decisions(store, stage)
    done = sum(1 for paper in papers if paper in decided)
    return _progress(stage, done, len(papers), "screened" if stage == FILTER else "assessed")


def _progress(
    checkpoint: str,
    done: int,
    total: int,
    what: str,
    unit: Literal["papers", "studies"] = "papers",
) -> Progress:
    return Progress(checkpoint=checkpoint, unit=unit, done=done, total=total, what=what)
