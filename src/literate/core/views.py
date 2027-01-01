"""What each checkpoint looks like: the facts ``literate show`` prints and the API returns.

:func:`checkpoint_view` builds a :class:`View` for a checkpoint: an ordered set of facts, each with
its JSON value and its text line, plus an optional free-text block (a draft). The CLI prints a view
as lines or as one JSON object; the API returns its facts. One function serves both, so the two
never drift apart (SPEC §3.9).
"""

from __future__ import annotations

import contextlib
import re
from typing import Any

from literate.core.amend import amendments
from literate.core.answers import (
    adopted_questions,
    answer_checks_due,
    blind_papers,
    final_answers,
    review_calibration_report,
)
from literate.core.calibration import calibration_report, checks_due
from literate.core.decisions import (
    included_papers,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.dual import hidden_verdicts, is_dual, shown_final_decisions
from literate.core.flow import full_runs, queries_approval
from literate.core.holdout import check_state
from literate.core.learning import learning_needs
from literate.core.miss_rate import miss_rate
from literate.core.models import PaperRecord
from literate.core.prisma import identification
from literate.core.protocol import Protocol, ProtocolError, protocol_from_yaml
from literate.core.queryplan import QueryPlanError, plan_from_yaml
from literate.core.snowball import SnowballError, draft_from_yaml
from literate.core.store_api import Store
from literate.export.citations import citation_keys


class View:
    """Facts in order, each a JSON value and a text line, and an optional text block."""

    def __init__(self) -> None:
        self.facts: dict[str, Any] = {}
        self.lines: list[str] = []

    def fact(self, key: str, value: Any, line: str | None = None) -> None:
        """Record ``key: value``; ``line`` is the text form (default ``key: <value>``)."""
        self.facts[key] = value
        self.lines.append(f"{key}: {plain(value)}" if line is None else line)

    def data(self, key: str, value: Any) -> None:
        """Record ``key: value`` for JSON only (structured data the text block already shows)."""
        self.facts[key] = value

    def text(self, block: str) -> None:
        """A free-text block (a draft); in JSON it is the ``text`` field."""
        self.facts["text"] = block
        self.lines.append(block)


def plain(value: Any) -> str:
    """A value as text: booleans ``true``/``false``, ``None`` as ``-``, lists comma-joined."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "-"
    if isinstance(value, list | tuple):
        return ", ".join(plain(v) for v in value)
    return str(value)


_CITED = re.compile(r"\[([^\[\]]+)\]")


def report_citations(store: Store, text: str) -> list[dict[str, Any]]:
    """Each citation key that ``text`` (a report) uses, in order of first use, with its paper id, a
    short author-year ``label`` and the title, for the web app to link (H5-14). Keys come from
    :func:`~literate.export.citations.citation_keys` over the library, as the report's do; like
    ``render_report`` and the exports, this assumes the library has not gained a paper whose key
    collides with a cited one since the report was written (the letter suffix could then move)."""
    papers = [store.read_paper(pid) for pid in store.list_papers()]
    by_key = {key: pid for pid, key in citation_keys(papers).items()}
    records = {paper.id: paper for paper in papers}
    used: list[str] = []
    for group in _CITED.findall(text):
        for key in (part.strip() for part in group.split(";")):
            if key in by_key and key not in used:
                used.append(key)
    return [
        {
            "key": key,
            "paper_id": by_key[key],
            "label": citation_label(records[by_key[key]]),
            "title": records[by_key[key]].title,
        }
        for key in used
    ]


def citation_label(paper: PaperRecord) -> str:
    """``Smith, 2024``, ``Smith & Jones, 2024`` or ``Smith et al., 2024``; with no authors, the
    start of the title (up to a colon, at most 32 characters). ``n.d.`` when there is no year."""
    year = str(paper.year) if paper.year else "n.d."
    names = [_surname(a) for a in paper.authors if a.strip()]
    if not names:
        head = (
            " ".join(paper.title.split(":")[0].split())
            or " ".join(paper.title.split())
            or "Untitled"
        )
        who = head if len(head) <= 32 else head[:31].rstrip() + "…"
    elif len(names) == 1:
        who = names[0]
    elif len(names) == 2:
        who = f"{names[0]} & {names[1]}"
    else:
        who = f"{names[0]} et al."
    return f"{who}, {year}"


def _surname(author: str) -> str:
    """``Smith`` from ``Smith, Jane`` or ``Jane Smith``."""
    author = author.strip()
    if "," in author:
        return author.split(",")[0].strip()
    return author.split()[-1]


PENDING_VIEWS: dict[str, str] = {
    "filter.fulltext": "full-text screening has nothing to show yet (H8-3)",
    "appraisal": "appraisal has nothing to show yet (H8-5)",
}
"""Checkpoints of the systematic review contract whose view their own issue adds; until then,
``show`` says so instead of falling through to another stage's content."""


def checkpoint_view(store: Store, checkpoint: str) -> View:
    """The facts ``literate show`` prints for ``checkpoint`` (any checkpoint but ``done``)."""
    out = View()
    _fill(store, checkpoint, out)
    return out


def _fill(store: Store, checkpoint: str, out: View) -> None:
    out.fact("slug", store.slug)
    out.fact("checkpoint", checkpoint)
    if checkpoint == "gather.upload":
        papers = [store.read_paper(paper_id) for paper_id in store.list_papers()]
        out.fact(
            "papers",
            [{"id": p.id, "title": p.title, "year": p.year, "pages": p.page_count} for p in papers],
            "\n".join(
                f"{p.id}  {p.year or '-'}  {p.page_count or 0:>3} pp  {p.title}" for p in papers
            )
            or "no papers in the library yet",
        )
        return
    if checkpoint == "gather.search":
        _show_search(store, out)
        return
    if checkpoint == "gather.snowball":
        _show_snowball(store, out)
        return
    if checkpoint == "filter":
        _show_filter(store, out)
        return
    if checkpoint in PENDING_VIEWS:  # H8-0: the stage's own view comes with its track
        out.fact("view", None, PENDING_VIEWS[checkpoint])
        return
    if checkpoint == "review":
        _show_review(store, out)
        return
    if checkpoint == "synthesis":
        latest = store.read_latest("report")
        if latest is None:
            out.fact("version", None, "nothing to show: no report yet (literate run … synthesis)")
            out.data("citations", [])
            return
        out.fact("document", "report")
        out.fact("version", latest[0])
        out.text(latest[1])
        out.data("citations", report_citations(store, latest[1]))
        return
    if checkpoint == "project":
        settings = store.settings.model_dump()
        out.fact("name", store.meta.name)
        out.fact("review_type", store.meta.review_type)
        lines = "\n".join(f"  {key}: {plain(value)}" for key, value in settings.items())
        out.fact("settings", settings, f"settings:\n{lines}")
        return
    latest = store.read_latest("protocol")  # scoping: the draft protocol
    if latest is None:
        out.fact("version", None, "nothing to show: the project has no protocol yet")
        return
    version, text = latest
    out.fact("document", "protocol")
    out.fact("version", version)
    # the structured protocol, for the web form (H1-12b); a file it cannot read has none
    with contextlib.suppress(ProtocolError):
        out.data("protocol", protocol_from_yaml(text).model_dump(mode="json"))
    made = amendments(store)
    if made:  # after scoping: who amended the adopted protocol, and why (H1-11b)
        out.fact(
            "amendments",
            [a.model_dump(mode="json") for a in made],
            "\n".join(
                f"amended v{a.from_version} -> v{a.version} by {a.by}: {a.reason}" for a in made
            ),
        )
    out.text(text)


def _show_search(store: Store, out: View) -> None:
    """The latest query plan, whether its queries are approved, and its full runs if any."""
    latest = store.read_latest("query_plan")
    if latest is None:
        out.fact(
            "version",
            None,
            "nothing to show: no query plan of the old search step; the queries are in query "
            "help (#973)",
        )
        _show_identification(store, out)  # a project with no plan file left still has its counts
        return
    version, text = latest
    approval = queries_approval(store)
    approver = approval[1] if approval is not None and approval[0] == version else None
    out.fact("document", "query_plan")
    out.fact("version", version)
    out.fact(
        "queries_approved_by",
        approver,
        f"queries approved by: {approver}" if approver else "queries: not approved",
    )
    out.text(text)
    # an unreadable plan has no structured form; the text shows it and approving it says why
    with contextlib.suppress(QueryPlanError):
        out.data("plan", plan_from_yaml(text).model_dump(mode="json"))
    if approver:
        runs = full_runs(store, version)
        out.fact(
            "runs",
            [
                {
                    "run_id": r.run_id,
                    "database": r.database,
                    "status": r.status,
                    "hits": r.hits,
                    "total": r.total,
                    "reason": r.reason,
                }
                for r in runs
            ],
            "\n".join(
                f"{r.database}  {r.status}  {r.hits} of {r.total if r.total is not None else '?'}"
                + (f"  ({r.reason})" if r.reason else "")
                for r in runs
            )
            or "runs: none yet",
        )
    _show_identification(store, out)


def _show_identification(store: Store, out: View) -> None:
    """The identification counts, naming any merged plan whose file is missing (#308)."""
    counts = identification(store)
    if counts.databases or counts.missing_plans:
        missing = (
            f"; plan file missing for version {plain(list(counts.missing_plans))}"
            if counts.missing_plans
            else ""
        )
        out.fact(
            "identification",
            counts.model_dump(mode="json"),
            f"identified: {counts.records_from_databases} from databases, "
            f"{counts.records_from_uploads} uploaded; {counts.duplicates_removed} duplicates "
            f"removed; {counts.records_after_duplicates_removed} after duplicates removed{missing}",
        )


def _show_snowball(store: Store, out: View) -> None:
    """The latest snowball draft, and what citation searching has added to the library."""
    latest = store.read_latest("snowball")
    if latest is None:
        out.fact(
            "version",
            None,
            "nothing to show: no snowball draft (citation searching is not a step any more, #973)",
        )
        return
    version, text = latest
    out.fact("document", "snowball")
    out.fact("version", version)
    out.text(text)
    with contextlib.suppress(SnowballError):  # unreadable: the text above still shows it
        out.data("draft", draft_from_yaml(text).model_dump(mode="json"))
    counts = identification(store)
    if counts.records_from_citation_searching:
        out.fact(
            "records_from_citation_searching",
            counts.records_from_citation_searching,
            f"added by citation searching: {counts.records_from_citation_searching}",
        )


_FILTER_ORDER = {"unsure": 0, "include": 1, "exclude": 2}


def _adopted_criteria(store: Store) -> list[dict[str, str]]:
    """The adopted protocol's criteria (id, kind, text); none before scoping is approved."""
    version = store.meta.protocol_version
    if version < 1:
        return []
    protocol = protocol_from_yaml(store.read_version("protocol", version))
    return [
        {"id": c.id, "kind": kind, "text": c.text}
        for kind, criteria in (("inclusion", protocol.inclusion), ("exclusion", protocol.exclusion))
        for c in criteria
    ]


def _show_filter(store: Store, out: View) -> None:
    """Each paper's current agent decision, unsure first, then include, then exclude."""
    out.data("criteria", _adopted_criteria(store))
    current = latest_agent_decisions(store)
    papers = store.list_papers()
    hidden = hidden_verdicts(store)  # a blind check paper, or not yet decided blind (H8-4)
    blind = [p for p in papers if p in hidden]
    rows = sorted(
        (current[p] for p in papers if p in current and p not in blind),
        key=lambda d: (_FILTER_ORDER[d.decision], d.paper_id),
    )
    out.fact(
        "decisions",
        [
            {
                "paper_id": d.paper_id,
                "decision": d.decision,
                "criterion": d.criterion,
                "confidence": d.confidence,
                "reason": d.reason,
                "checks": [c.model_dump(mode="json") for c in d.checks],
            }
            for d in rows
        ],
        "\n".join(
            f"{d.decision:<8} {d.paper_id}  {d.criterion}  {d.confidence:.2f}  {d.reason}"
            for d in rows
        )
        or "no decisions yet (literate run … filter)",
    )
    if blind:  # the verdict waits for the person's own decision (H3-6, H8-4)
        out.fact(
            "hidden",
            blind,
            f"hidden until you label them ({'blind screening' if is_dual(store) else 'blind check'}"
            f"): {', '.join(blind)}",
        )
    unscreened = [p for p in papers if p not in current]
    if unscreened:
        out.fact("unscreened", unscreened, f"unscreened: {', '.join(unscreened)}")
    human = latest_human_decisions(store)
    out.fact(
        "human_decisions",
        [
            {
                "paper_id": d.paper_id,
                "decision": d.decision,
                "criterion": d.criterion,
                "reason": d.reason,
                "by": d.by,
            }
            for d in sorted(human.values(), key=lambda d: d.paper_id)
        ],
        "\n".join(
            f"person   {d.paper_id}  {d.decision}  {d.criterion}  by {d.by}: {d.reason}"
            for d in sorted(human.values(), key=lambda d: d.paper_id)
        )
        or "no decisions by a person yet",
    )
    report = calibration_report(store)
    agreement = "-" if report.agreement is None else f"{report.agreement:.2f}"
    kappa = "-" if report.kappa is None else f"{report.kappa:.2f}"
    out.fact(
        "calibration",
        report.model_dump(mode="json"),
        f"calibration: {len(report.labelled)} of {len(report.sample)} labelled, "
        f"{report.n} compared, agreement {agreement}, kappa {kappa}"
        + "".join(
            f"\n  disagree {d.paper_id}: agent {d.agent}, person {d.human}"
            for d in report.disagreements
        ),
    )
    if (
        report.sample
        and len(report.labelled) == len(report.sample)
        and learning_needs(store, report.sample) is None
    ):  # the check comes after the sample is labelled and the rounds are complete
        state = check_state(store, report.sample)
        out.fact(
            "check",
            state.model_dump(mode="json"),
            f"blind check: {state.status}"
            + (f", papers {', '.join(state.papers)}" if state.papers else "")
            + (
                ""
                if state.latest is None or state.latest.kappa is None
                else f", latest kappa {state.latest.kappa:.2f}"
            ),
        )
    final = shown_final_decisions(store)
    totals = {"include": 0, "exclude": 0, "unsure": 0}
    for item in final.values():
        totals[item.decision.decision] += 1
    by_people = sum(item.source == "person" for item in final.values())
    out.fact(
        "final",
        {**totals, "by_people": by_people},
        f"final: {totals['include']} include, {totals['exclude']} exclude, "
        f"{totals['unsure']} unsure ({by_people} by people)",
    )
    measured = miss_rate(store)
    if measured is not None:  # a person started a miss-rate check (H13-9)
        out.fact(
            "miss_rate",
            measured.view(),
            f"miss-rate check: {len(measured.checked)} of {len(measured.sample)} checked, "
            f"{len(measured.misses)} missed"
            + ("" if measured.recall is None else f", estimated recall {measured.recall:.2f}"),
        )
    due = checks_due(store)
    out.fact(
        "checks_due",
        due,
        "checks due: "
        + (
            f"{len(due)} ({', '.join(due[:10])}{', …' if len(due) > 10 else ''})" if due else "none"
        ),
    )


_CHECK_ORDER = {"not_found": 0, "wrong_page": 1, "fuzzy": 2, "exact": 3, None: 4}


def _questions(protocol: Protocol | None) -> list[dict[str, Any]]:
    """The protocol's extract questions, the ones answered per paper (id, text, answer type,
    categories); none without a protocol."""
    if protocol is None:
        return []
    return [
        {"id": q.id, "text": q.text, "answer_type": q.answer_type, "categories": list(q.categories)}
        for q in protocol.extract_questions
    ]


def _show_review(store: Store, out: View) -> None:
    """The final answers, failed quote checks first (SPEC §3.8), with who gave each; notes."""
    final = final_answers(store)
    included = included_papers(store)
    version = store.meta.protocol_version
    adopted = protocol_from_yaml(store.read_version("protocol", version)) if version >= 1 else None
    out.data("questions", _questions(adopted))
    out.data("included", list(included))
    rows = [(paper, item) for paper, by_question in final.items() for item in by_question.values()]
    rows.sort(key=lambda r: (_CHECK_ORDER[r[1].answer.quote_check], r[0], r[1].answer.question_id))
    out.fact(
        "answers",
        [
            {**item.answer.model_dump(mode="json", exclude={"time"}), "source": item.source}
            for _, item in rows
        ],
        "\n".join(
            f"{item.answer.quote_check or 'not reported':<12} {item.source:<6} {paper}  "
            f"{item.answer.question_id}  {item.answer.answer}"
            + (f'  (p. {item.answer.page}: "{item.answer.quote}")' if item.answer.found else "")
            for paper, item in rows
        )
        or "no answers yet (literate run … review)",
    )
    questions = set(adopted_questions(store))
    done = {p for p, by_question in final.items() if questions <= by_question.keys()}
    unanswered = [p for p in included if p not in done]
    if unanswered:
        out.fact("unanswered", unanswered, f"unanswered: {', '.join(unanswered)}")
    if not any(item.source == "agent" for row in final.values() for item in row.values()):
        out.fact("calibration", None, "calibration: not needed (no agent answers)")
    elif adopted is not None:
        report = review_calibration_report(store, adopted)
        agreement = "-" if report.agreement is None else f"{report.agreement:.2f}"
        checked = len(report.sample) - len(report.unchecked) - len(report.unanswered)
        out.fact(
            "calibration",
            report.model_dump(mode="json"),
            f"calibration: {checked} of {len(report.sample)} sample papers checked, "
            f"{report.compared} answers compared, agreement {agreement}"
            + (
                f"; to give again: {', '.join(report.again[:10])}"
                + (", …" if len(report.again) > 10 else "")
                if report.again
                else ""
            ),
        )
    out.data("chat_withheld", blind_papers(store))  # the page says why the chat is silent on them
    due = [f"{p} {q}" for p, q in answer_checks_due(store)]
    shown = ", ".join(due[:10]) + (", …" if len(due) > 10 else "")
    out.fact("checks_due", due, f"checks due: {len(due)} ({shown})" if due else "checks due: none")
    notes = store.list_notes()
    if notes:
        out.fact("notes", notes, f"notes: {', '.join(notes)}")
