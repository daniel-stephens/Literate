"""Reports excluded at full text, with their reasons, as CSV (PRISMA 2020 item 16b, H8-3).

PRISMA 2020 item 16b asks a systematic review to cite the studies that might appear to meet the
inclusion criteria but were excluded, and to explain why. :func:`fulltext_excluded_csv` gives every
report excluded at ``filter.fulltext`` (:func:`~literate.core.fulltext.fulltext_exclusions`) with
its one reason: a protocol criterion id and its text, or ``other`` with the person's words. Reports
not retrieved are not exclusions and are not listed. A review type without full-text screening
gets the header alone.
"""

from __future__ import annotations

from literate.core.decisions import FULLTEXT, OTHER
from literate.core.dual import hidden_verdicts
from literate.core.fulltext import fulltext_exclusions
from literate.core.protocol import protocol_from_yaml
from literate.core.store import ProjectStore
from literate.export.citations import citation_keys
from literate.export.tables import table

FULLTEXT_EXCLUDED = "fulltext_excluded.csv"
COLUMNS = (
    "id",
    "citation_key",
    "title",
    "year",
    "venue",
    "doi",
    "reason_id",
    "reason_text",
    "reason",
    "decided_by",
    "protocol_version",
)


def fulltext_excluded_csv(store: ProjectStore) -> str:
    """Every report excluded at full text (library order) with its one reason."""
    version = store.meta.protocol_version
    criteria: dict[str, str] = {}
    if version >= 1:
        protocol = protocol_from_yaml(store.read_version("protocol", version))
        criteria = {c.id: c.text for c in (*protocol.inclusion, *protocol.exclusion)}
    hidden = hidden_verdicts(store, FULLTEXT)  # an agent verdict not yet shown (H8-4)
    excluded = [d for d in fulltext_exclusions(store) if d.paper_id not in hidden]
    keys = citation_keys([store.read_paper(p) for p in store.list_papers()])
    rows = []
    for decision in excluded:
        paper = store.read_paper(decision.paper_id)
        reason_id = decision.criterion
        if reason_id == OTHER:
            text = "other reason"
        else:
            text = criteria.get(reason_id, f"[{reason_id}: not in the adopted protocol]")
        rows.append(
            [
                paper.id,
                keys[paper.id],
                paper.title,
                "" if paper.year is None else str(paper.year),
                paper.venue or "",
                paper.doi or "",
                reason_id,
                text,
                decision.reason,
                decision.by,
                str(decision.protocol_version),
            ]
        )
    return table(COLUMNS, rows)


def export_fulltext(store: ProjectStore) -> list[str]:
    """Write ``fulltext_excluded.csv`` under ``reports/``; returns its name."""
    store.write_report_artifact(FULLTEXT_EXCLUDED, fulltext_excluded_csv(store))
    return [FULLTEXT_EXCLUDED]
