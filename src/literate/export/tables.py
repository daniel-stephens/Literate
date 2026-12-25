"""The screening record and the charting table as CSV (SPEC §3.8 synthesis output, H4-6).

A scoping review reports what was decided about each paper and what was charted from each included
one (PRISMA-ScR items 9 to 11 and 17). :func:`screening_csv` gives every library paper's final
screening decision (a person's over the agent's, :func:`~literate.core.decisions.final_decisions`)
with the criterion's text; :func:`charting_csv` gives every included paper's final answer to each
extract question of the adopted protocol (:func:`~literate.core.answers.final_answers`) with its
evidence. Gap questions are answered across the papers in the report, so they have no column.
Citation keys are those of ``references.bib`` and the report. Cells are escaped as in
``papers.csv`` (:func:`~literate.export.citations.csv_cell`).
"""

from __future__ import annotations

import csv
from io import StringIO

from literate.core.answers import FinalAnswer, final_answers
from literate.core.decisions import (
    FULLTEXT,
    MANUAL,
    UNSCREENED,
    included_papers,
    last_screening_stage,
)
from literate.core.dual import (
    adjudications,
    agent_before_reveal,
    blind_decisions,
    hidden_verdicts,
    is_dual,
    shown_final_decisions,
)
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.store_api import Store
from literate.export.citations import citation_keys, csv_cell

SCREENING_ARTIFACT = "screening.csv"
CHARTING_ARTIFACT = "charting.csv"
SCREENING_COLUMNS = (
    "id",
    "citation_key",
    "title",
    "year",
    "source",
    "found_via",
    "decision",
    "criterion",
    "criterion_text",
    "reason",
    "confidence",
    "decided_by",
    "decided_as",
    "protocol_version",
)
DUAL_COLUMNS = ("blind", "agent_before_reveal", "adjudication", "adjudicated_by")
"""Added to ``screening.csv`` in a two-reviewer review (H8-4): whether the person's screening
decision was blind, the agent's decision before the reveal (only once the person decided blind),
and the adjudication and who made it."""
FULLTEXT_DUAL_COLUMNS = (
    "fulltext_decision",
    "fulltext_blind",
    "fulltext_agent_before_reveal",
    "fulltext_adjudication",
    "fulltext_adjudicated_by",
)
"""Added after :data:`DUAL_COLUMNS` in a two-reviewer review whose type screens full texts
(#415): the same record for the ``filter.fulltext`` phase, with the final full-text decision
first. Empty for a paper that was not screened at full text, or whose report was later marked
not retrieved or excluded again at title and abstract."""
CHARTING_FIXED = ("id", "citation_key", "title", "year")
"""The charting table's first columns; two per extract question follow."""


def screening_csv(store: Store) -> str:
    """Every library paper (library order) with its final screening decision, if any.

    ``decided_as`` is ``person`` or ``agent``. ``criterion`` holds one or more criterion ids joined
    by commas (an agent's ``include`` names every inclusion criterion); ``criterion_text`` gives
    each id's text in the adopted protocol, joined by ``"; "``, with an id the adopted protocol no
    longer has (dropped by an amendment) shown as ``[I3: not in the adopted protocol]``. ``manual``
    (a person's reason outside the criteria) has no text. An unscreened paper's decision cells are
    empty. A two-reviewer review adds :data:`DUAL_COLUMNS`, and :data:`FULLTEXT_DUAL_COLUMNS`
    when its type screens full texts.
    """
    papers = [store.read_paper(paper_id) for paper_id in store.list_papers()]
    keys = citation_keys(papers)
    decided = shown_final_decisions(store)  # no hidden agent verdict (H3-6, H8-4)
    criteria = _criteria(_adopted(store))
    dual = is_dual(store)
    blinds, agent = blind_decisions(store), agent_before_reveal(store)
    adjudicated = adjudications(store)
    fulltext = dual and FULLTEXT in store.settings.checkpoints
    if fulltext:
        ft_final = shown_final_decisions(store, FULLTEXT)  # no hidden agent verdict
        ft_blinds = blind_decisions(store, FULLTEXT)
        ft_agent = agent_before_reveal(store, FULLTEXT)
        ft_adjudicated = adjudications(store, FULLTEXT)
    rows = []
    for paper in papers:
        row = [
            paper.id,
            keys[paper.id],
            paper.title,
            "" if paper.year is None else str(paper.year),
            paper.source,
            paper.found_via,
        ]
        final = decided.get(paper.id)
        if final is None:
            row += [""] * (len(SCREENING_COLUMNS) - len(row))
        else:
            d = final.decision
            row += [
                d.decision,
                d.criterion,
                _criterion_text(d.criterion, criteria),
                d.reason,
                f"{d.confidence:g}",
                d.by,
                final.source,
                str(d.protocol_version),
            ]
        if dual:
            blind, settled = blinds.get(paper.id), adjudicated.get(paper.id)
            before = agent.get(paper.id) if blind is not None else None
            row += [
                "" if paper.id not in decided else "yes" if blind is not None else "no",
                before.decision if before is not None else "",
                settled.decision if settled is not None else "",
                settled.by if settled is not None else "",
            ]
        if fulltext:
            # One set of papers for all five cells: those with a shown final full-text decision.
            # A report decided and then marked not retrieved, or excluded again at title and
            # abstract, is no longer screened here, and phase_report leaves it out too.
            final = ft_final.get(paper.id)
            if final is None:
                row += [""] * len(FULLTEXT_DUAL_COLUMNS)
            else:
                blind, settled = ft_blinds.get(paper.id), ft_adjudicated.get(paper.id)
                before = ft_agent.get(paper.id) if blind is not None else None
                row += [
                    final.decision.decision,
                    "yes" if blind is not None else "no",
                    before.decision if before is not None else "",
                    settled.decision if settled is not None else "",
                    settled.by if settled is not None else "",
                ]
        rows.append(row)
    header = (
        (*SCREENING_COLUMNS, *DUAL_COLUMNS, *(FULLTEXT_DUAL_COLUMNS if fulltext else ()))
        if dual
        else SCREENING_COLUMNS
    )
    return table(header, rows)


def charting_csv(store: Store) -> str:
    """Every included paper (library order) with its final answer to each extract question.

    Each question has two columns, ``Qn: <question>`` (the answer, or ``not reported``) and
    ``Qn evidence`` (``p. N: "quote" (check; person|agent)``); a question with no answer leaves
    both empty. Before scoping is approved there are no questions and no rows.
    """
    protocol = _adopted(store)
    questions = protocol.extract_questions if protocol is not None else ()
    header = list(CHARTING_FIXED)
    for q in questions:
        header += [f"{q.id}: {q.text}", f"{q.id} evidence"]
    if protocol is None:
        return table(header, [])
    papers = {paper_id: store.read_paper(paper_id) for paper_id in store.list_papers()}
    keys = citation_keys(list(papers.values()))
    answers = final_answers(store)
    rows = []
    hidden = hidden_verdicts(store, last_screening_stage(store))
    for paper_id in (p for p in included_papers(store) if p not in hidden):
        paper = papers[paper_id]
        row = [paper.id, keys[paper.id], paper.title, "" if paper.year is None else str(paper.year)]
        for q in questions:
            final = answers.get(paper_id, {}).get(q.id)
            row += ["", ""] if final is None else [final.answer.answer, _evidence(final)]
        rows.append(row)
    return table(header, rows)


def export_tables(store: Store) -> list[str]:
    """Write ``screening.csv`` and ``charting.csv`` under ``reports/``; returns their names."""
    store.write_report_artifact(SCREENING_ARTIFACT, screening_csv(store))
    store.write_report_artifact(CHARTING_ARTIFACT, charting_csv(store))
    return [SCREENING_ARTIFACT, CHARTING_ARTIFACT]


def _evidence(final: FinalAnswer) -> str:
    answer = final.answer
    if not answer.found:
        return ""
    check = answer.quote_check or "unchecked"
    return f'p. {answer.page}: "{answer.quote}" ({check}; {final.source})'


def _adopted(store: Store) -> Protocol | None:
    version = store.meta.protocol_version
    if version < 1:
        return None
    return protocol_from_yaml(store.read_version("protocol", version))


def _criterion_text(criterion: str, criteria: dict[str, str]) -> str:
    texts = []
    for cid in (part.strip() for part in criterion.split(",")):
        if not cid or cid == MANUAL:
            continue
        if cid == UNSCREENED:
            texts.append("the agent could not screen this paper")
            continue
        texts.append(criteria.get(cid, f"[{cid}: not in the adopted protocol]"))
    return "; ".join(texts)


def _criteria(protocol: Protocol | None) -> dict[str, str]:
    if protocol is None:
        return {}
    return {c.id: c.text for c in (*protocol.inclusion, *protocol.exclusion)}


def table(header: tuple[str, ...] | list[str], rows: list[list[str]]) -> str:
    """A CSV with ``header`` and ``rows``, every cell escaped by :func:`csv_cell`."""
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([csv_cell(h) for h in header])
    for row in rows:
        writer.writerow([csv_cell(cell) for cell in row])
    return buffer.getvalue()
