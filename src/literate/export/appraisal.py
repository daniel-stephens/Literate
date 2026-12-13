"""The appraisal table: every included study's judgement on each item (H8-5; PRISMA 2020 items
11 and 18, the risk-of-bias or quality assessment of each study).

:func:`appraisal_csv` gives one row per study and item of its current appraisal, with the
judgement, its reason, the quote with its report, page and quote check, and who made it (a person,
or still only the agent); an item the agent left for a person and no person has judged yet is a
row with no judgement, the reason, and status ``needs_person``. No overall score is computed:
each criterion is reported on its own (the MMAT 2018 user guide discourages an overall score,
"How to score?"). :func:`appraisal_table` is the per-study summary for the report, studies as
rows and items as columns.
"""

from __future__ import annotations

from literate.core.appraisal import (
    current,
    included_studies,
    is_final,
    needs_person,
    project_tool,
)
from literate.core.store import ProjectStore
from literate.export.tables import table

APPRAISAL_ARTIFACT = "appraisal.csv"
APPRAISAL_COLUMNS = (
    "study_id",
    "reports",
    "design",
    "design_reason",
    "tool",
    "category",
    "item_id",
    "criterion",
    "judgement",
    "reason",
    "quote",
    "paper_id",
    "page",
    "check",
    "by",
    "status",
)


def appraisal_csv(store: ProjectStore) -> str:
    """The appraisal table as CSV; only the header for a review type that does not appraise."""
    if store.settings.appraisal_tool is None:
        return table(APPRAISAL_COLUMNS, [])
    tool = project_tool(store)
    texts = {c.id: c.text for c in tool.all_items()}
    now = current(store, tool)
    left = needs_person(store, tool)
    rows = []
    for study in included_studies(store):
        for record in now.get(study.study_id, {}).values():
            rows.append(
                [
                    study.study_id,
                    "; ".join(study.report_ids),
                    study.design or "",
                    study.design_reason or "",
                    f"{tool.id} ({tool.version})",
                    record.category or "",
                    record.item_id,
                    texts.get(record.item_id, ""),
                    record.judgement,
                    record.reason,
                    record.quote or "",
                    record.paper_id if record.quote else "",
                    "" if record.page is None else str(record.page),
                    record.quote_check or "",
                    record.by,
                    "final" if is_final(record) else "draft",
                ]
            )
        for gap in left.get(study.study_id, []):
            rows.append(
                [
                    study.study_id,
                    "; ".join(study.report_ids),
                    study.design or "",
                    study.design_reason or "",
                    f"{tool.id} ({tool.version})",
                    gap.category or "",
                    gap.item_id,
                    texts.get(gap.item_id, ""),
                    "",
                    gap.reason,
                    *([""] * 5),
                    "needs_person",
                ]
            )
    return table(APPRAISAL_COLUMNS, rows)


def appraisal_table(store: ProjectStore) -> str:
    """A Markdown table for the report: one row per included study, its design, and each item's
    judgement (``*`` marks one a person has not yet confirmed); empty when nothing is appraised."""
    if store.settings.appraisal_tool is None:
        return ""
    tool = project_tool(store)
    now = current(store, tool)
    targets = [s for s in included_studies(store) if s.study_id in now]
    if not targets:
        return ""
    items = [c.id for c in tool.all_items() if any(c.id in now[s.study_id] for s in targets)]
    lines = [
        "| Study | Design | " + " | ".join(items) + " |",
        "|---|---|" + "---|" * len(items),
    ]
    for study in targets:
        cells = []
        for item in items:
            record = now[study.study_id].get(item)
            cells.append(
                "" if record is None else record.judgement + ("" if is_final(record) else "*")
            )
        design = (study.design or "").replace("|", "/")
        lines.append(f"| {study.study_id} | {design} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def export_appraisal(store: ProjectStore) -> list[str]:
    """Write ``appraisal.csv`` under ``reports/``; returns its name."""
    store.write_report_artifact(APPRAISAL_ARTIFACT, appraisal_csv(store))
    return [APPRAISAL_ARTIFACT]
