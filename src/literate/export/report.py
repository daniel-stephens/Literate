"""Every export of a project at once: PRISMA counts and diagram, BibTeX and CSV (SPEC §3.8, H4-4).

:func:`export_all` writes ``reports/prisma.json``, ``reports/prisma.md``,
``reports/references.bib`` and ``reports/papers.csv`` through the store, which is the only writer.
"""

from __future__ import annotations

import json

from literate.core.prisma import Prisma, prisma, render_prisma
from literate.core.store import ProjectStore
from literate.export.citations import BIBTEX_ARTIFACT, CSV_ARTIFACT, export_library

PRISMA_JSON = "prisma.json"
PRISMA_DIAGRAM = "prisma.md"


def export_all(store: ProjectStore) -> tuple[list[str], Prisma]:
    """Write all exports; returns the file names (under ``reports/``) and the PRISMA counts."""
    counts = prisma(store)
    store.write_report_artifact(
        PRISMA_JSON, json.dumps(counts.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    )
    store.write_report_artifact(PRISMA_DIAGRAM, render_prisma(counts))
    export_library(store)
    return [PRISMA_JSON, PRISMA_DIAGRAM, BIBTEX_ARTIFACT, CSV_ARTIFACT], counts
