"""Every export of a project at once: PRISMA counts and diagram, BibTeX and CSV (SPEC §3.8, H4-4).

:func:`export_all` writes ``reports/prisma.json``, ``reports/prisma.md``,
``reports/references.bib``, ``reports/papers.csv``, and the screening record and charting table
(``reports/screening.csv``, ``reports/charting.csv``, H4-6), and the search-strategy appendix
(``reports/search_strategy.md`` and ``.csv``, H4-7), the appraisal table (``reports/appraisal.csv``,
H8-5), the reports excluded at full text (``reports/fulltext_excluded.csv``, H8-3), and the methods
section generated from the log and the data bundle (``reports/methods.md``,
``reports/availability.zip``, H8-8) through the store, which is the only writer.
"""

from __future__ import annotations

import json

from literate.core.prisma import Prisma, Prisma2020, prisma_flow, render_prisma
from literate.core.store import ProjectStore
from literate.export.appraisal import APPRAISAL_ARTIFACT, export_appraisal
from literate.export.checklist import CHECKLIST_CSV, CHECKLIST_MD, export_checklist
from literate.export.citations import BIBTEX_ARTIFACT, CSV_ARTIFACT, export_library
from literate.export.fulltext import FULLTEXT_EXCLUDED, export_fulltext
from literate.export.methods import AVAILABILITY_ZIP, METHODS_MD, export_methods
from literate.export.prisma2020 import (
    CHECKLIST_2020_CSV,
    CHECKLIST_2020_MD,
    PRISMA_2020_BUNDLE,
    export_prisma_2020_checklist,
)
from literate.export.strategy import STRATEGY_CSV, STRATEGY_MD, export_strategy
from literate.export.tables import CHARTING_ARTIFACT, SCREENING_ARTIFACT, export_tables

PRISMA_JSON = "prisma.json"
PRISMA_DIAGRAM = "prisma.md"
EXPORT_FILES = (
    PRISMA_JSON,
    PRISMA_DIAGRAM,
    BIBTEX_ARTIFACT,
    CSV_ARTIFACT,
    SCREENING_ARTIFACT,
    CHARTING_ARTIFACT,
    STRATEGY_MD,
    STRATEGY_CSV,
    APPRAISAL_ARTIFACT,
    FULLTEXT_EXCLUDED,
    CHECKLIST_MD,
    CHECKLIST_CSV,
    METHODS_MD,
    AVAILABILITY_ZIP,
)
"""Every file :func:`export_all` writes under ``reports/`` for a review reported against
PRISMA-ScR, in the order it writes them; with :data:`CHECKLIST_2020_FILES`, the same set as the
store's ``REPORT_ARTIFACTS``; ``tests/core/test_prisma_flow.py::test_export_all_writes_every_file``
holds them and what :func:`export_all` returns together."""

CHECKLIST_2020_FILES = (CHECKLIST_2020_MD, CHECKLIST_2020_CSV)
"""The checklist files a review reported against PRISMA 2020 gets instead of PRISMA-ScR's."""


def export_files(store: ProjectStore) -> tuple[str, ...]:
    """The files :func:`export_all` writes for ``store``: :data:`EXPORT_FILES`, with the PRISMA
    2020 checklist in place of PRISMA-ScR's for a review reported against PRISMA 2020."""
    if store.settings.reporting_checklist != PRISMA_2020_BUNDLE:
        return EXPORT_FILES
    swap = {CHECKLIST_MD: CHECKLIST_2020_MD, CHECKLIST_CSV: CHECKLIST_2020_CSV}
    return tuple(swap.get(name, name) for name in EXPORT_FILES)


def export_all(store: ProjectStore) -> tuple[list[str], Prisma | Prisma2020]:
    """Write all exports; returns the file names (under ``reports/``) and the PRISMA counts.

    A systematic review's ``prisma.json`` and ``prisma.md`` hold the PRISMA 2020 two-phase flow
    (H8-7); any other review's hold the flow of H4-4, unchanged.
    """
    counts = prisma_flow(store)
    store.write_report_artifact(
        PRISMA_JSON, json.dumps(counts.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    )
    store.write_report_artifact(PRISMA_DIAGRAM, render_prisma(counts))
    export_library(store)
    tables = export_tables(store)
    strategy = export_strategy(store)
    appraisal = export_appraisal(store)
    fulltext = export_fulltext(store)
    if store.settings.reporting_checklist == PRISMA_2020_BUNDLE:
        checklist = export_prisma_2020_checklist(store)
    else:
        checklist = export_checklist(store)
    methods = export_methods(store)  # last: the bundle holds every file before it
    files = [
        PRISMA_JSON,
        PRISMA_DIAGRAM,
        BIBTEX_ARTIFACT,
        CSV_ARTIFACT,
        *tables,
        *strategy,
        *appraisal,
    ]
    return [*files, *fulltext, *checklist, *methods], counts
