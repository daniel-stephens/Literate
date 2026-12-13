"""Studies and their reports (H8-0, contract C5).

PRISMA 2020 counts *studies* and *reports* apart: a study may have several reports, such as a
preprint, a conference paper and a journal version. Linking them makes one study; none of them is
excluded. ``studies.jsonl`` holds :class:`~literate.core.models.Study` records, the newest per
``study_id`` winning; a library paper that no current study lists is its own study, with its
paper id as the study id.
"""

from __future__ import annotations

from literate.core.models import Study
from literate.core.store import ProjectStore

SYSTEM = "literate"
"""The ``by`` of a study that no record made: an unlinked paper as a study of one report."""


def studies(store: ProjectStore) -> dict[str, Study]:
    """Every study of the library, by study id.

    The newest record per study id holds; a paper belongs to the study whose record listed it
    last, so linking a report elsewhere takes it from its earlier study (which keeps its other
    reports, its primary moving to the first of them, and disappears if none is left). Every
    library paper no study lists is a study of its own. Linked studies come first, in the order
    their records were made, then the unlinked papers in library order.
    """
    latest: dict[str, Study] = {}
    for record in store.read("studies"):
        latest.pop(record.study_id, None)  # re-insert, so the dict keeps the newest order
        latest[record.study_id] = record
    owner: dict[str, str] = {}
    for record in latest.values():  # oldest first: a later record takes a paper over
        for paper in record.report_ids:
            owner[paper] = record.study_id
    result: dict[str, Study] = {}
    for sid, record in latest.items():
        kept = [paper for paper in record.report_ids if owner[paper] == sid]
        if not kept:
            continue
        if kept != record.report_ids:
            primary = record.primary_report if record.primary_report in kept else kept[0]
            record = record.model_copy(update={"report_ids": kept, "primary_report": primary})
        result[sid] = record
    for paper in store.list_papers():
        if paper not in owner:
            result[paper] = Study(
                study_id=paper, report_ids=[paper], primary_report=paper, by=SYSTEM
            )
    return result


def study_of(store: ProjectStore, paper_id: str) -> Study:
    """The study ``paper_id`` reports: its linked study, else itself as a study of one report."""
    for record in studies(store).values():
        if paper_id in record.report_ids:
            return record
    return Study(study_id=paper_id, report_ids=[paper_id], primary_report=paper_id, by=SYSTEM)
