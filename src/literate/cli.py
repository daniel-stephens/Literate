"""The ``literate`` command line (SPEC §3.9).

``new``, ``status``, ``approve``, ``send-back``, ``show`` and ``edit`` work on a project folder
through :class:`~literate.core.flow.ProjectFlow`; ``run scoping`` runs the scoping agent on the
selected runtime; ``run gather.search`` runs the query agent, or the approved queries after
``approve-queries``; ``run gather.snowball`` looks up citations and runs the snowball agent;
``run filter`` screens the library with the filter agent; ``run review`` answers the included
papers; ``run synthesis`` drafts the report. The CLI never writes a file itself and never imports
a vendor SDK (runtimes are built by :func:`~literate.runtime.select.make_runtime`). ``export``
writes the PRISMA counts and diagram, BibTeX and CSV through the store; ``eval`` runs the
evaluation on the benchmark papers (SPEC §6). Output is
plain text, one fact per line, or one JSON object with ``--json``.

Exit codes: 0 success; 1 the agent ran and its checkpoint failed; 2 a usage or user error (unknown
project, forbidden transition, bad name or file); 3 a command that is not implemented yet.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO, cast

import yaml

from literate import __version__
from literate.core.answers import (
    AnswerError,
    adopted_questions,
    answer_checks_due,
    final_answers,
    review_calibration_report,
)
from literate.core.brief import BriefMissingError
from literate.core.calibration import calibration_report, checks_due
from literate.core.decisions import (
    MANUAL,
    DecisionError,
    final_decisions,
    included_papers,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.flow import ProjectFlow, full_runs, queries_approval
from literate.core.machine import StageMachine, TransitionError
from literate.core.paths import InvalidNameError, projects_root, validate_filename
from literate.core.prisma import identification
from literate.core.protocol import ProtocolError, parse_question_list, protocol_from_yaml
from literate.core.review_types import REVIEW_TYPES, UnknownBundleError, bundle_names
from literate.core.stages import CHECKPOINTS, is_checkpoint
from literate.core.store import ProjectStore, StoreError
from literate.evaluation import EvalError, run_eval, write_result
from literate.export.report import export_all
from literate.ingest.upload import UploadError, upload_files
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.select import RUNTIME_ENV, make_runtime, runtime_name_from_env
from literate.stages.chat import HISTORY, chat_turn
from literate.stages.filter import run_filter
from literate.stages.review import run_review
from literate.stages.scoping import run_scoping
from literate.stages.search import run_query_agent, run_searches
from literate.stages.snowball import run_snowball
from literate.stages.synthesis import run_synthesis

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USER_ERROR = 2
EXIT_NOT_YET = 3

NOT_YET: dict[str, str] = {}
"""Commands in SPEC §3.9 that later backlog items deliver, and which item."""

RUN_LATER: dict[str, str] = {
    "gather.upload": "no agent: add papers with `literate upload`",
}
"""Checkpoints whose agent a later backlog item delivers; ``run`` exits 3 naming it."""

CLI_ACTOR = "literate-cli"
"""The ``by`` recorded for the drafting/submit transitions `new` makes itself. Never approvals."""


class CliError(Exception):
    """A user error the CLI reports on stderr with :data:`EXIT_USER_ERROR`."""


# ---- output --------------------------------------------------------------------------------------


class Output:
    """Collects one command's facts and prints them as lines or as one JSON object."""

    def __init__(self, stream: TextIO, as_json: bool) -> None:
        self._stream = stream
        self._json = as_json
        self._facts: dict[str, Any] = {}
        self._lines: list[str] = []

    def fact(self, key: str, value: Any, line: str | None = None) -> None:
        """Record ``key: value``; ``line`` is the text form (default ``key: <value>``).

        In text mode booleans print as ``true``/``false``, lists and tuples comma-separated and
        ``None`` as ``-``; JSON mode keeps the values as they are.
        """
        self._facts[key] = value
        self._lines.append(f"{key}: {_plain(value)}" if line is None else line)

    def text(self, block: str) -> None:
        """A free-text block (a draft); in JSON mode it is the ``text`` field."""
        self._facts["text"] = block
        self._lines.append(block)

    def flush(self) -> None:
        """Write everything collected."""
        if self._json:
            self._stream.write(
                json.dumps(self._facts, indent=2, sort_keys=True, default=str) + "\n"
            )
        else:
            self._stream.write("\n".join(self._lines) + "\n")


def _plain(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "-"
    if isinstance(value, list | tuple):
        return ", ".join(_plain(v) for v in value)
    return str(value)


# ---- helpers -------------------------------------------------------------------------------------


def _root(args: argparse.Namespace) -> Path:
    return Path(args.projects_dir) if args.projects_dir else projects_root()


def _open(args: argparse.Namespace) -> ProjectStore:
    return ProjectStore.open(_root(args), args.slug)


def _checkpoint(name: str) -> str:
    if not is_checkpoint(name) or name == "done":
        expected = ", ".join(c for c in CHECKPOINTS if c != "done")
        raise CliError(f"unknown checkpoint {name!r}; expected one of {expected}")
    return name


def _human(args: argparse.Namespace) -> str:
    by = (args.by if args.by is not None else os.environ.get("USER", "")).strip()
    if not by:
        raise CliError("--by is required (or set $USER): approvals must name a person")
    return by


# ---- commands ------------------------------------------------------------------------------------


def cmd_new(args: argparse.Namespace, out: Output) -> int:
    """Create a project (brief v1 included) and submit ``project`` for the user's approval."""
    if not args.name.strip():
        raise CliError("--name must not be empty")
    flow = ProjectFlow.create(
        _root(args), args.slug, args.name, args.type, args.bundle or args.type, by=CLI_ACTOR
    )
    store, machine = flow.store, flow.machine
    out.fact("slug", store.slug)
    out.fact("name", store.meta.name)
    out.fact("review_type", store.meta.review_type)
    out.fact("settings_bundle", store.meta.settings_bundle)
    out.fact("path", str(store.path))
    out.fact("checkpoint", machine.current_checkpoint)
    out.fact("status", machine.status)
    out.fact(
        "next",
        f"literate approve {store.slug} project --by <you>",
        f"next: review the settings with `literate show {store.slug} project`, "
        f"then `literate approve {store.slug} project --by <you>`",
    )
    return EXIT_OK


def cmd_status(args: argparse.Namespace, out: Output) -> int:
    """Where the project is and how much it has done and spent."""
    store = _open(args)
    machine = StageMachine(store)
    out.fact("slug", store.slug)
    out.fact("name", store.meta.name)
    out.fact("review_type", store.meta.review_type)
    out.fact("settings_bundle", store.meta.settings_bundle)
    out.fact("protocol_version", store.meta.protocol_version)
    out.fact("checkpoint", machine.current_checkpoint)
    out.fact("status", machine.status)
    out.fact("done", machine.is_done)
    out.fact("papers", len(store.list_papers()))
    out.fact("decisions", len(store.read("decisions")))
    out.fact("answers", len(store.read("answers")))
    spent = sum(c.usd for c in store.read("costs"))
    out.fact("spent_usd", spent, f"spent_usd: {spent:.4f}")
    notes = machine.send_back_notes(machine.current_checkpoint)
    out.fact("send_back_notes", notes, f"send_back_notes: {len(notes)}")
    return EXIT_OK


def cmd_approve(args: argparse.Namespace, out: Output) -> int:
    """Approve the current checkpoint as a person; the only way a stage advances."""
    flow = ProjectFlow(_open(args))
    checkpoint = _checkpoint(args.checkpoint)
    brief_version = flow.approve(checkpoint, by=_human(args))
    out.fact("approved", checkpoint)
    out.fact("checkpoint", flow.machine.current_checkpoint)
    out.fact("status", flow.machine.status)
    out.fact("done", flow.machine.is_done)
    out.fact(
        "brief_version",
        brief_version,
        f"brief_version: {brief_version}"
        if brief_version is not None
        else "brief_version: not updated (see events.jsonl)",
    )
    return EXIT_OK


def cmd_send_back(args: argparse.Namespace, out: Output) -> int:
    """Send the current checkpoint back to drafting with a note for the agent."""
    if not args.note.strip():
        raise CliError("--note must say what to change")
    store = _open(args)
    machine = StageMachine(store)
    checkpoint = _checkpoint(args.checkpoint)
    machine.send_back(checkpoint, args.note, by=_human(args))
    out.fact("sent_back", checkpoint)
    out.fact("checkpoint", machine.current_checkpoint)
    out.fact("status", machine.status)
    out.fact("note", args.note)
    return EXIT_OK


def cmd_show(args: argparse.Namespace, out: Output) -> int:
    """Print the latest draft for a checkpoint."""
    store = _open(args)
    checkpoint = _checkpoint(args.checkpoint)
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
        return EXIT_OK
    if checkpoint == "gather.search":
        return _show_search(store, out)
    if checkpoint == "gather.snowball":
        return _show_snowball(store, out)
    if checkpoint == "filter":
        return _show_filter(store, out)
    if checkpoint == "review":
        return _show_review(store, out)
    if checkpoint == "synthesis":
        latest = store.read_latest("report")
        if latest is None:
            out.fact("version", None, "nothing to show: no report yet (literate run … synthesis)")
            return EXIT_OK
        out.fact("document", "report")
        out.fact("version", latest[0])
        out.text(latest[1])
        return EXIT_OK
    if checkpoint == "project":
        settings = store.settings.model_dump()
        out.fact("name", store.meta.name)
        out.fact("review_type", store.meta.review_type)
        lines = "\n".join(f"  {key}: {_plain(value)}" for key, value in settings.items())
        out.fact("settings", settings, f"settings:\n{lines}")
        return EXIT_OK
    latest = store.read_latest("protocol")  # scoping: the draft protocol
    if latest is None:
        out.fact("version", None, "nothing to show: the project has no protocol yet")
        return EXIT_OK
    version, text = latest
    out.fact("document", "protocol")
    out.fact("version", version)
    out.text(text)
    return EXIT_OK


def _show_search(store: ProjectStore, out: Output) -> int:
    """The latest query plan, whether its queries are approved, and its full runs if any."""
    latest = store.read_latest("query_plan")
    if latest is None:
        out.fact(
            "version", None, "nothing to show: no query plan yet (literate run … gather.search)"
        )
        return EXIT_OK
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
    counts = identification(store)
    if counts.databases:
        out.fact(
            "identification",
            counts.model_dump(mode="json"),
            f"identified: {counts.records_from_databases} from databases, "
            f"{counts.records_from_uploads} uploaded; {counts.duplicates_removed} duplicates "
            f"removed; {counts.records_after_duplicates_removed} after duplicates removed",
        )
    return EXIT_OK


def _show_snowball(store: ProjectStore, out: Output) -> int:
    """The latest snowball draft, and what citation searching has added to the library."""
    latest = store.read_latest("snowball")
    if latest is None:
        out.fact(
            "version",
            None,
            "nothing to show: no snowball draft yet (literate run … gather.snowball)",
        )
        return EXIT_OK
    version, text = latest
    out.fact("document", "snowball")
    out.fact("version", version)
    out.text(text)
    counts = identification(store)
    if counts.records_from_citation_searching:
        out.fact(
            "records_from_citation_searching",
            counts.records_from_citation_searching,
            f"added by citation searching: {counts.records_from_citation_searching}",
        )
    return EXIT_OK


def _run_snowball(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run gather.snowball``: the citation lookups, then the snowball agent's selection."""
    store = flow.store
    tracker, runtime = _runtime(args, store)
    outcome = run_snowball(flow, runtime, tracker, request=args.request or "", model=args.model)
    out.fact("checkpoint", "gather.snowball")
    out.fact("status", flow.machine.status)
    out.fact("ok", outcome.ok)
    out.fact("stop_reason", outcome.stop_reason)
    out.fact("draft_version", outcome.draft_version)
    out.fact("candidates", outcome.candidates)
    out.fact("selected", outcome.selected)
    out.fact("cost_usd", outcome.cost_usd, f"cost_usd: {outcome.cost_usd:.4f}")
    if outcome.ok:
        out.fact("next", f"literate show {store.slug} gather.snowball, then approve or send-back")
        return EXIT_OK
    out.fact("reason", outcome.reason)
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write(f"literate: gather.snowball failed: {outcome.reason}\n")
    return EXIT_FAILED


_FILTER_ORDER = {"unsure": 0, "include": 1, "exclude": 2}


def _show_filter(store: ProjectStore, out: Output) -> int:
    """Each paper's current agent decision, unsure first, then include, then exclude."""
    current = latest_agent_decisions(store)
    papers = store.list_papers()
    rows = sorted(
        (current[p] for p in papers if p in current),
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
    final = final_decisions(store)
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
    due = checks_due(store)
    out.fact(
        "checks_due",
        due,
        "checks due: "
        + (
            f"{len(due)} ({', '.join(due[:10])}{', …' if len(due) > 10 else ''})" if due else "none"
        ),
    )
    return EXIT_OK


_CHECK_ORDER = {"not_found": 0, "wrong_page": 1, "fuzzy": 2, "exact": 3, None: 4}


def _show_review(store: ProjectStore, out: Output) -> int:
    """The final answers, failed quote checks first (SPEC §3.8), with who gave each; notes."""
    final = final_answers(store)
    included = included_papers(store)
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
    version = store.meta.protocol_version
    questions = set(adopted_questions(store))
    done = {p for p, by_question in final.items() if questions <= by_question.keys()}
    unanswered = [p for p in included if p not in done]
    if unanswered:
        out.fact("unanswered", unanswered, f"unanswered: {', '.join(unanswered)}")
    if not any(item.source == "agent" for row in final.values() for item in row.values()):
        out.fact("calibration", None, "calibration: not needed (no agent answers)")
    elif version >= 1:
        report = review_calibration_report(
            store, protocol_from_yaml(store.read_version("protocol", version))
        )
        agreement = "-" if report.agreement is None else f"{report.agreement:.2f}"
        checked = len(report.sample) - len(report.unchecked) - len(report.unanswered)
        out.fact(
            "calibration",
            report.model_dump(mode="json"),
            f"calibration: {checked} of {len(report.sample)} sample papers checked, "
            f"{report.compared} answers compared, agreement {agreement}",
        )
    due = [f"{p} {q}" for p, q in answer_checks_due(store)]
    shown = ", ".join(due[:10]) + (", …" if len(due) > 10 else "")
    out.fact("checks_due", due, f"checks due: {len(due)} ({shown})" if due else "checks due: none")
    notes = store.list_notes()
    if notes:
        out.fact("notes", notes, f"notes: {', '.join(notes)}")
    return EXIT_OK


def _run_synthesis(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run synthesis``: the synthesis agent drafts the report, then it is submitted."""
    store = flow.store
    tracker, runtime = _runtime(args, store)
    outcome = run_synthesis(flow, runtime, tracker, request=args.request or "", model=args.model)
    out.fact("checkpoint", "synthesis")
    out.fact("status", flow.machine.status)
    out.fact("ok", outcome.ok)
    out.fact("stop_reason", outcome.stop_reason)
    out.fact("report_version", outcome.report_version)
    for key in ("questions", "themes", "gaps", "contradictions", "cited"):
        out.fact(key, getattr(outcome, key))
    out.fact("cost_usd", outcome.cost_usd, f"cost_usd: {outcome.cost_usd:.4f}")
    if outcome.ok:
        out.fact("next", f"literate show {store.slug} synthesis, then approve or send-back")
        return EXIT_OK
    out.fact("reason", outcome.reason)
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write(f"literate: synthesis failed: {outcome.reason}\n")
    return EXIT_FAILED


def _run_review(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run review``: answer every included paper without current answers, then submit."""
    store = flow.store
    tracker, runtime = _runtime(args, store)
    outcome = run_review(
        flow,
        runtime,
        tracker,
        request=args.request or "",
        model=args.model,
        max_papers=args.max_papers,
    )
    out.fact("checkpoint", "review")
    out.fact("status", flow.machine.status)
    out.fact("ok", outcome.ok)
    out.fact("stop_reason", outcome.stop_reason)
    out.fact("answered", outcome.answered)
    out.fact("found", outcome.found)
    out.fact("not_reported", outcome.not_reported)
    out.fact(
        "quote_checks",
        outcome.quote_checks,
        "quote checks: " + ", ".join(f"{n} {k}" for k, n in outcome.quote_checks.items()),
    )
    out.fact("cost_usd", outcome.cost_usd, f"cost_usd: {outcome.cost_usd:.4f}")
    if outcome.ok:
        out.fact("next", f"literate show {store.slug} review, then approve or send-back")
        return EXIT_OK
    if outcome.stop_reason == "needs_verification":  # waiting for the person, not a failure
        out.fact("to_check", list(outcome.missing), f"to check: {', '.join(outcome.missing)}")
        out.fact(
            "next",
            f"literate answer {store.slug} <paper> <Q> --verify (or --answer …) for every "
            f"question of those papers, then run review again",
        )
        return EXIT_OK
    out.fact("missing", list(outcome.missing))
    out.fact("reason", outcome.reason)
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write(f"literate: review failed: {outcome.reason}\n")
    return EXIT_FAILED


def _run_filter(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run filter``: screen every paper without a current decision, then submit."""
    store = flow.store
    tracker, runtime = _runtime(args, store)
    outcome = run_filter(
        flow,
        runtime,
        tracker,
        request=args.request or "",
        model=args.model,
        max_papers=args.max_papers,
    )
    out.fact("checkpoint", "filter")
    out.fact("status", flow.machine.status)
    out.fact("ok", outcome.ok)
    out.fact("stop_reason", outcome.stop_reason)
    out.fact("screened", outcome.screened)
    out.fact(
        "counts",
        outcome.counts,
        "counts: " + ", ".join(f"{n} {k}" for k, n in outcome.counts.items()),
    )
    out.fact("cost_usd", outcome.cost_usd, f"cost_usd: {outcome.cost_usd:.4f}")
    if outcome.ok:
        out.fact("next", f"literate show {store.slug} filter, then approve or send-back")
        return EXIT_OK
    if outcome.stop_reason == "needs_labels":  # waiting for the person, not a failure
        out.fact("to_label", list(outcome.missing), f"to label: {', '.join(outcome.missing)}")
        out.fact(
            "next",
            f"literate decide {store.slug} <paper> <include|exclude|unsure> --reason … "
            f"(or --file labels.yaml), then run filter again",
        )
        return EXIT_OK
    out.fact("missing", list(outcome.missing))
    out.fact("reason", outcome.reason)
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write(f"literate: filter failed: {outcome.reason}\n")
    return EXIT_FAILED


def cmd_approve_queries(args: argparse.Namespace, out: Output) -> int:
    """Approve the latest query plan so its queries can run (the first gather.search review)."""
    flow = ProjectFlow(_open(args))
    version = flow.approve_queries(by=_human(args))
    out.fact("approved_plan", version)
    out.fact("checkpoint", flow.machine.current_checkpoint)
    out.fact("status", flow.machine.status)
    out.fact("next", f"literate run {flow.store.slug} gather.search  (runs the approved queries)")
    return EXIT_OK


def _run_search(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run gather.search``: the approved queries if their turn has come, else the query agent."""
    store = flow.store
    approval = queries_approval(store)
    latest = store.list_versions("query_plan")
    out.fact("checkpoint", "gather.search")
    if (
        flow.machine.status in ("drafting", "failed")
        and approval is not None
        and latest
        and approval[0] == latest[-1]
    ):
        if args.request or args.runtime or args.model:
            raise CliError(
                "the approved queries run without a model; --request, --runtime and --model "
                "are for drafting a plan"
            )
        results = run_searches(flow)
        out.fact("status", flow.machine.status)
        out.fact("plan_version", results.plan_version)
        out.fact(
            "runs",
            [
                {"database": r.database, "status": r.status, "hits": r.hits, "total": r.total}
                for r in results.runs
            ],
            results.summary,
        )
        out.fact("next", f"literate show {store.slug} gather.search, then approve or send-back")
        return EXIT_OK
    tracker, runtime = _runtime(args, store)
    outcome = run_query_agent(flow, runtime, tracker, request=args.request or "", model=args.model)
    out.fact("status", flow.machine.status)
    out.fact("ok", outcome.ok)
    out.fact("stop_reason", outcome.stop_reason)
    out.fact("plan_version", outcome.plan_version)
    out.fact("cost_usd", outcome.cost_usd, f"cost_usd: {outcome.cost_usd:.4f}")
    if outcome.ok:
        out.fact(
            "next",
            f"literate show {store.slug} gather.search, then approve-queries or send-back",
        )
        return EXIT_OK
    out.fact("reason", outcome.reason)
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write(f"literate: gather.search failed: {outcome.reason}\n")
    return EXIT_FAILED


def cmd_run(args: argparse.Namespace, out: Output) -> int:
    """Run the agent of a checkpoint (``scoping``, ``gather.search``, ``gather.snowball``,
    ``filter``)."""
    checkpoint = _checkpoint(args.checkpoint)
    runnable = ("scoping", "gather.search", "gather.snowball", "filter", "review", "synthesis")
    if checkpoint not in runnable:
        later = RUN_LATER.get(checkpoint, "no agent: a person completes this checkpoint")
        sys.stderr.write(f"literate: `run {checkpoint}` is not implemented yet; {later}.\n")
        return EXIT_NOT_YET
    flow = ProjectFlow(_open(args))
    machine = flow.machine
    if machine.current_checkpoint != checkpoint or machine.status in (
        "awaiting_review",
        "approved",
    ):
        raise CliError(
            f"cannot run {checkpoint}: the project is at {machine.current_checkpoint} "
            f"({machine.status})"
        )
    if checkpoint != "scoping" and args.questions:
        raise CliError("--questions is for scoping only")
    if checkpoint not in ("filter", "review") and args.max_papers is not None:
        raise CliError("--max-papers is for filter and review only")
    if args.max_papers is not None and args.max_papers < 1:
        raise CliError("--max-papers must be at least 1")
    if checkpoint == "gather.search":
        return _run_search(args, out, flow)
    if checkpoint == "gather.snowball":
        return _run_snowball(args, out, flow)
    if checkpoint == "filter":
        return _run_filter(args, out, flow)
    if checkpoint == "review":
        return _run_review(args, out, flow)
    if checkpoint == "synthesis":
        return _run_synthesis(args, out, flow)
    lists = _question_lists(flow.store, [Path(p) for p in args.questions])  # before any write
    tracker, runtime = _runtime(args, flow.store)
    existing = set(flow.store.list_files())  # an identical list already there is reused
    names = [n if n in existing else flow.store.add_file(n, data).name for n, data in lists]
    outcome = run_scoping(
        flow, runtime, tracker, question_files=names, request=args.request or "", model=args.model
    )
    out.fact("checkpoint", checkpoint)
    out.fact("status", flow.machine.status)
    out.fact("ok", outcome.ok)
    out.fact("stop_reason", outcome.stop_reason)
    out.fact("protocol_version", outcome.protocol_version)
    out.fact("cost_usd", outcome.cost_usd, f"cost_usd: {outcome.cost_usd:.4f}")
    if outcome.ok:
        out.fact(
            "next", f"literate show {flow.store.slug} scoping, then approve, edit or send-back"
        )
        return EXIT_OK
    out.fact("reason", outcome.reason)
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write(f"literate: {checkpoint} failed: {outcome.reason}\n")
    return EXIT_FAILED


def _question_lists(store: ProjectStore, paths: list[Path]) -> list[tuple[str, bytes]]:
    """Read, name-check and parse every question list before anything is written.

    Each list is stored as ``files/<its name>``. Two lists with the same name, or a list whose name
    is already taken in ``files/`` by different content, are refused: one would replace the other.
    """
    lists: list[tuple[str, bytes]] = []
    for path in paths:
        name = validate_filename(path.name)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise CliError(f"cannot read {path}: {exc.strerror or exc}") from exc
        parse_question_list(data, name)
        if any(name == seen for seen, _ in lists):
            raise CliError(f"two question lists are named {name!r}; rename one")
        if name in store.list_files() and store.read_file(name) != data:
            raise CliError(f"files/{name} already holds a different file; rename your list")
        lists.append((name, data))
    return lists


def _runtime(args: argparse.Namespace, store: ProjectStore) -> tuple[CostTracker, AgentRuntime]:
    """The cost tracker and the runtime named by ``--runtime`` or ``$LITERATE_RUNTIME``."""
    try:
        name = args.runtime or runtime_name_from_env()
        tracker = CostTracker(store)
    except ValueError as exc:  # unknown runtime name, bad LITERATE_BUDGET_USD
        raise CliError(str(exc)) from exc
    try:
        return tracker, make_runtime(name, tracker)
    except (ValueError, RuntimeConfigError) as exc:  # unknown name, no API key; bugs propagate
        raise CliError(f"cannot start the {name} runtime: {exc}") from exc


def cmd_chat(args: argparse.Namespace, out: Output) -> int:
    """Send a message to the project chat, or print the recent chat with no message."""
    flow = ProjectFlow(_open(args))
    if args.message is None:
        messages = flow.store.read("chat")[-HISTORY:]
        out.fact(
            "messages",
            [m.model_dump(mode="json") for m in messages],
            "\n".join(f"[{m.role}] {m.text}" for m in messages) or "no chat messages yet",
        )
        return EXIT_OK
    if not args.message.strip():
        raise CliError("the message must not be blank")
    tracker, runtime = _runtime(args, flow.store)
    try:
        reply = chat_turn(flow, runtime, tracker, args.message, model=args.model)
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    out.fact("ok", reply.ok)
    out.fact("cost_usd", reply.cost_usd, f"cost_usd: {reply.cost_usd:.4f}")
    if not reply.ok:
        out.fact("reason", reply.reason)
        out.flush()
        sys.stderr.write(f"literate: the chat agent failed: {reply.reason}\n")
        return EXIT_FAILED
    out.fact("reply", reply.reply, str(reply.reply))
    if reply.action is not None:
        out.fact(
            "proposed",
            reply.action.model_dump(),
            f"proposed: {reply.action.command}\n"
            "(run it yourself to do it; the chat never acts alone)",
        )
    return EXIT_OK


def cmd_edit(args: argparse.Namespace, out: Output) -> int:
    """Replace the scoping draft with the person's edited protocol file."""
    checkpoint = _checkpoint(args.checkpoint)
    if checkpoint != "scoping":
        raise CliError(
            f"only the scoping protocol can be edited; {checkpoint} has no editable draft"
        )
    by = _human(args)
    path = Path(args.file)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read {path}: {exc}") from exc
    flow = ProjectFlow(_open(args))
    version = flow.edit_protocol(text, by=by)
    out.fact("edited", checkpoint)
    out.fact("protocol_version", version)
    out.fact("status", flow.machine.status)
    return EXIT_OK


def cmd_decide(args: argparse.Namespace, out: Output) -> int:
    """Record a person's screening decision on one paper, or every row of a labels file."""
    by = _human(args)
    if args.file is not None:
        if args.paper is not None or args.decision is not None:
            raise CliError("give either a paper and a decision, or --file, not both")
        rows = _label_rows(Path(args.file))
    else:
        if args.paper is None or args.decision is None:
            raise CliError("give a paper and a decision (include, exclude, unsure), or --file")
        if not args.reason:
            raise CliError("--reason is required")
        rows = [(args.paper, args.decision, args.criterion, args.reason)]
    flow = ProjectFlow(_open(args))
    decisions = flow.decide(rows, by=by)
    out.fact("recorded", len(decisions))
    out.fact(
        "decisions",
        [
            {"paper_id": d.paper_id, "decision": d.decision, "criterion": d.criterion}
            for d in decisions
        ],
        "\n".join(f"{d.paper_id}  {d.decision}  {d.criterion}" for d in decisions),
    )
    return EXIT_OK


def cmd_confirm(args: argparse.Namespace, out: Output) -> int:
    """Confirm the agent's current decisions as yours: the named papers, or all with ``--all``."""
    by = _human(args)
    if bool(args.papers) == bool(args.all):
        raise CliError("name the papers to confirm, or give --all")
    flow = ProjectFlow(_open(args))
    records, skipped = flow.confirm(args.papers or None, by=by, only=args.only)
    out.fact("confirmed", len(records))
    out.fact(
        "decisions",
        [{"paper_id": d.paper_id, "decision": d.decision} for d in records],
        "\n".join(f"{d.paper_id}  {d.decision}  {d.criterion}" for d in records)
        or "nothing to confirm",
    )
    if skipped:
        out.fact("skipped", skipped, f"skipped (already decided by a person): {', '.join(skipped)}")
    return EXIT_OK


def cmd_submit(args: argparse.Namespace, out: Output) -> int:
    """Submit ``filter`` or ``review`` done by people alone (the manual path)."""
    checkpoint = _checkpoint(args.checkpoint)
    if checkpoint not in ("filter", "review"):
        raise CliError(
            f"only filter and review can be submitted by hand; {checkpoint} is submitted by its run"
        )
    flow = ProjectFlow(_open(args))
    if checkpoint == "filter":
        summary = flow.submit_manual_filter(by=_human(args))
    else:
        summary = flow.submit_manual_review(by=_human(args))
    out.fact("checkpoint", checkpoint)
    out.fact("status", flow.machine.status)
    out.fact("summary", summary)
    out.fact("next", f"literate show {flow.store.slug} {checkpoint}, then approve or send-back")
    return EXIT_OK


def cmd_answer(args: argparse.Namespace, out: Output) -> int:
    """Verify the agent's answer, or record your own (found with a quote, or not reported)."""
    by = _human(args)
    modes = sum([args.verify, args.answer is not None, args.not_reported])
    if modes != 1:
        raise CliError("give exactly one of --verify, --answer or --not-reported")
    flow = ProjectFlow(_open(args))
    if args.verify:
        if args.quote is not None or args.page is not None:
            raise CliError("--quote and --page go with --answer")
        record = flow.verify(args.paper, args.question, by=by)
    else:
        if args.not_reported and (args.quote is not None or args.page is not None):
            raise CliError("a not reported answer has no --quote or --page")
        (record,) = flow.answer(
            [
                (
                    args.paper,
                    args.question,
                    not args.not_reported,
                    args.answer or "",
                    args.quote,
                    args.page,
                )
            ],
            by=by,
        )
    out.fact("paper_id", record.paper_id)
    out.fact("question_id", record.question_id)
    out.fact("answer", record.answer)
    out.fact("quote_check", record.quote_check, f"quote_check: {record.quote_check or '-'}")
    out.fact("by", record.by)
    return EXIT_OK


def cmd_note(args: argparse.Namespace, out: Output) -> int:
    """Write your review note for a paper (``notes/<paper>.md``; the latest replaces it)."""
    by = _human(args)
    if (args.text is None) == (args.file is None):
        raise CliError("give the note with --text or --file")
    if args.file is not None:
        try:
            text = Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CliError(f"cannot read {args.file}: {exc}") from exc
    else:
        text = args.text
    flow = ProjectFlow(_open(args))
    flow.write_note(args.paper, text, by=by)
    out.fact("paper_id", args.paper)
    out.fact("note", f"notes/{args.paper}.md")
    return EXIT_OK


def _label_rows(path: Path) -> list[tuple[str, str, str, str]]:
    """The rows of a labels file: ``labels: [{paper, decision, criterion, reason}]``.

    ``criterion`` defaults to ``manual``; ``provisional`` and other top-level keys are allowed.
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise CliError(f"{path} is not valid YAML: {' '.join(str(exc).split())[:200]}") from exc
    labels = data.get("labels") if isinstance(data, dict) else None
    if not isinstance(labels, list) or not labels:
        raise CliError(f"{path} must have a non-empty 'labels' list")
    rows = []
    for number, row in enumerate(labels, start=1):
        if not isinstance(row, dict) or not {"paper", "decision", "reason"} <= row.keys():
            raise CliError(f"{path}: label {number} needs paper, decision and reason")
        unknown = set(row) - {"paper", "decision", "criterion", "reason"}
        if unknown:
            raise CliError(f"{path}: label {number} has unknown keys: {', '.join(sorted(unknown))}")
        paper, decision, reason = row["paper"], row["decision"], row["reason"]
        criterion = row.get("criterion")
        if criterion is None:  # missing or null: a reason outside the criteria
            criterion = MANUAL
        if (
            not isinstance(paper, str | int)
            or isinstance(paper, bool)
            or not all(isinstance(v, str) for v in (decision, reason, criterion))
        ):
            raise CliError(
                f"{path}: label {number} needs text for paper, decision, criterion and reason"
            )
        rows.append((str(paper), decision, criterion, reason))
    return rows


def cmd_export(args: argparse.Namespace, out: Output) -> int:
    """Write the PRISMA counts and diagram, BibTeX and CSV under ``reports/``."""
    store = _open(args)
    try:
        files, counts = export_all(store)
    except OSError as exc:
        raise CliError(f"cannot write the reports: {exc.strerror or exc}") from exc
    out.fact(
        "files",
        [f"reports/{name}" for name in files],
        "files: " + ", ".join(f"reports/{n}" for n in files),
    )
    ident, screen, inc = counts.identification, counts.screening, counts.inclusion
    out.fact(
        "prisma",
        counts.model_dump(mode="json"),
        f"identified: {ident.records_from_databases} from databases, "
        f"{ident.records_from_uploads} uploaded, {ident.records_from_citation_searching} from "
        f"citation searching; {ident.duplicates_removed} duplicates removed\n"
        f"screened: {screen.screened}; excluded: {screen.excluded}; unsure: {screen.unsure}\n"
        f"included: {inc.included} ({inc.not_retrieved} not retrieved, {inc.with_answers} with "
        f"answers)",
    )
    return EXIT_OK


def cmd_eval(args: argparse.Namespace, out: Output) -> int:
    """Run the evaluation on the benchmark PDFs and write the metrics as JSON (SPEC §6)."""
    folder = Path(args.papers)
    pdfs = sorted(folder.glob("*.pdf")) if folder.is_dir() else []
    if not pdfs:
        raise CliError(f"no PDFs in {folder}")
    name = args.runtime or runtime_name_from_env()

    def runtime_for(tracker: CostTracker) -> AgentRuntime:
        try:
            return make_runtime(name, tracker)
        except (ValueError, RuntimeConfigError) as exc:
            raise CliError(f"cannot start the {name} runtime: {exc}") from exc

    def preflight() -> None:  # the adapters only keep the tracker when built
        runtime_for(cast(CostTracker, None))

    try:
        result = run_eval(
            _root(args),
            pdfs,
            Path(args.labels),
            runtime_for,
            slug=args.slug,
            model=args.model,
            preflight=preflight,
        )
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    if args.out is None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%d")
        target = Path(f"eval/results/{stamp}-{args.slug}.json")
    else:
        target = Path(args.out)
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    for key in (
        "reached",
        "stopped",
        "quote_check_rate",
        "filter_agreement",
        "filter_kappa",
        "answers_filled",
        "total_cost_usd",
        "total_wall_seconds",
    ):
        out.fact(key, getattr(result, key))
    return EXIT_OK if result.stopped is None else EXIT_FAILED


def cmd_upload(args: argparse.Namespace, out: Output) -> int:
    """Copy PDFs into the project and ingest them; drafts and submits ``gather.upload`` there."""
    flow = ProjectFlow(_open(args))
    try:
        report = upload_files(flow, [Path(p) for p in args.files], by=_human(args))
    except UploadError as exc:
        raise CliError(str(exc)) from exc
    lines = []
    for item in report.items:
        if not item.ok:
            lines.append(f"failed     {item.file}: {item.error}")
        elif item.duplicate:
            lines.append(f"duplicate  {item.file} = {item.paper_id} {item.title}")
        else:
            lines.append(f"added      {item.file} -> {item.paper_id} {item.title}")
    out.fact("files", [item.model_dump() for item in report.items], "\n".join(lines))
    out.fact("library_size", report.library_size)
    out.fact("checkpoint", flow.machine.current_checkpoint)
    out.fact("status", flow.machine.status)
    if report.submitted:
        out.fact("next", f"literate show {flow.store.slug} gather.upload, then approve it")
    if report.failed:
        out.flush()  # the report is still wanted; main does not flush for exit 1
        sys.stderr.write(f"literate: {report.failed} of {len(report.items)} files failed\n")
        return EXIT_FAILED
    return EXIT_OK


def cmd_serve(args: argparse.Namespace, out: Output) -> int:
    """Serve the HTTP API for the web UI until interrupted (127.0.0.1 by default)."""
    import uvicorn  # only this command needs the server

    from literate.api.app import create_app

    uvicorn.run(create_app(_root(args)), host=args.host, port=args.port, log_level="info")
    return EXIT_OK


def cmd_not_yet(args: argparse.Namespace, out: Output) -> int:
    """Placeholder for commands that later backlog items deliver."""
    sys.stderr.write(
        f"literate: `{args.command}` is not implemented yet; "
        f"it arrives with {NOT_YET[args.command]}.\n"
    )
    return EXIT_NOT_YET


Command = Callable[[argparse.Namespace, Output], int]


# ---- parser --------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """The argument parser for ``literate``."""
    parser = argparse.ArgumentParser(
        prog="literate",
        description="LITERATE: a literature review as approved stages. Agents propose, you decide.",
    )
    parser.add_argument("--version", "-V", action="version", version=f"literate {__version__}")
    parser.add_argument(
        "--projects-dir",
        metavar="DIR",
        default=None,
        help="folder holding all projects (default: $LITERATE_PROJECTS_DIR or ./projects)",
    )
    parser.add_argument(
        "--json", action="store_true", help="print one JSON object instead of lines"
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    new = sub.add_parser("new", help="create a project and submit its settings for approval")
    new.add_argument("slug", help="project folder name: [a-z0-9][a-z0-9-]*")
    new.add_argument("--name", required=True, help="human-readable project name")
    new.add_argument("--type", required=True, choices=REVIEW_TYPES, help="review type")
    new.add_argument(
        "--bundle", default=None, choices=bundle_names(), help="settings bundle (default: the type)"
    )
    new.set_defaults(func=cmd_new)

    status = sub.add_parser("status", help="current checkpoint, counts and spend")
    status.add_argument("slug")
    status.set_defaults(func=cmd_status)

    approve = sub.add_parser("approve", help="approve the current checkpoint (a person only)")
    approve.add_argument("slug")
    approve.add_argument("checkpoint", help="the checkpoint awaiting review, e.g. scoping")
    approve.add_argument("--by", default=None, help="your id (default: $USER)")
    approve.set_defaults(func=cmd_approve)

    send_back = sub.add_parser("send-back", help="send the current checkpoint back to drafting")
    send_back.add_argument("slug")
    send_back.add_argument("checkpoint")
    send_back.add_argument("--note", required=True, help="what the agent should change")
    send_back.add_argument("--by", default=None, help="your id (default: $USER)")
    send_back.set_defaults(func=cmd_send_back)

    show = sub.add_parser("show", help="print the latest draft of a checkpoint")
    show.add_argument("slug")
    show.add_argument("checkpoint")
    show.set_defaults(func=cmd_show)

    run_ = sub.add_parser(
        "run",
        help="run a checkpoint's agent (scoping to synthesis)",
    )
    run_.add_argument("slug")
    run_.add_argument("checkpoint", help="the checkpoint to draft, e.g. scoping")
    run_.add_argument(
        "--questions",
        action="append",
        default=[],
        metavar="FILE",
        help="your own question list (YAML or one per line); repeatable",
    )
    run_.add_argument("--request", default=None, help="extra instructions for the agent")
    run_.add_argument(
        "--runtime", default=None, help=f"agent runtime (default: ${RUNTIME_ENV} or openai)"
    )
    run_.add_argument("--model", default=None, help="model name for this run")
    run_.add_argument(
        "--max-papers", type=int, default=None, help="filter, review: try at most this many papers"
    )
    run_.set_defaults(func=cmd_run)

    approve_queries = sub.add_parser(
        "approve-queries", help="approve the query plan so its queries run (gather.search)"
    )
    approve_queries.add_argument("slug")
    approve_queries.add_argument("--by", default=None, help="your id (default: $USER)")
    approve_queries.set_defaults(func=cmd_approve_queries)

    decide = sub.add_parser("decide", help="record your screening decision on a paper (filter)")
    decide.add_argument("slug")
    decide.add_argument("paper", nargs="?", default=None, help="the paper id")
    decide.add_argument(
        "decision", nargs="?", default=None, choices=("include", "exclude", "unsure")
    )
    decide.add_argument(
        "--criterion", default=MANUAL, help="criterion ids joined by commas (default: manual)"
    )
    decide.add_argument("--reason", default=None, help="why (required for one paper)")
    decide.add_argument("--file", default=None, help="a labels file (YAML) instead of one paper")
    decide.add_argument("--by", default=None, help="your id (default: $USER)")
    decide.set_defaults(func=cmd_decide)

    confirm = sub.add_parser("confirm", help="confirm the filter agent's decisions as yours")
    confirm.add_argument("slug")
    confirm.add_argument("papers", nargs="*", metavar="PAPER", help="paper ids to confirm")
    confirm.add_argument("--all", action="store_true", help="every paper the agent decided")
    confirm.add_argument(
        "--only", default=None, choices=("include", "exclude", "unsure"), help="only these"
    )
    confirm.add_argument("--by", default=None, help="your id (default: $USER)")
    confirm.set_defaults(func=cmd_confirm)

    answer = sub.add_parser("answer", help="verify the review agent's answer, or give your own")
    answer.add_argument("slug")
    answer.add_argument("paper")
    answer.add_argument("question", help="the question id, e.g. Q1")
    answer.add_argument("--verify", action="store_true", help="confirm the agent's answer")
    answer.add_argument("--answer", default=None, help="your answer (found in the paper)")
    answer.add_argument("--quote", default=None, help="a verbatim quote supporting it")
    answer.add_argument("--page", type=int, default=None, help="the quote's page")
    answer.add_argument("--not-reported", action="store_true", help="the paper does not say")
    answer.add_argument("--by", default=None, help="your id (default: $USER)")
    answer.set_defaults(func=cmd_answer)

    note = sub.add_parser("note", help="write your review note for a paper")
    note.add_argument("slug")
    note.add_argument("paper")
    note.add_argument("--text", default=None, help="the note")
    note.add_argument("--file", default=None, help="read the note from a file")
    note.add_argument("--by", default=None, help="your id (default: $USER)")
    note.set_defaults(func=cmd_note)

    submit = sub.add_parser("submit", help="submit filter or review done by people alone")
    submit.add_argument("slug")
    submit.add_argument("checkpoint", help="filter or review")
    submit.add_argument("--by", default=None, help="your id (default: $USER)")
    submit.set_defaults(func=cmd_submit)

    upload = sub.add_parser("upload", help="add PDFs to the library (drives gather.upload)")
    upload.add_argument("slug")
    upload.add_argument("files", nargs="+", metavar="FILE", help="PDF files to add")
    upload.add_argument("--by", default=None, help="your id (default: $USER)")
    upload.set_defaults(func=cmd_upload)

    serve = sub.add_parser("serve", help="serve the HTTP API for the web UI")
    serve.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    serve.set_defaults(func=cmd_serve)

    chat = sub.add_parser("chat", help="talk to the project; the chat may propose a stage action")
    chat.add_argument("slug")
    chat.add_argument(
        "message",
        nargs="?",
        default=None,
        help="your message (none: show the chat); put -- before a message that starts with -",
    )
    chat.add_argument(
        "--runtime", default=None, help=f"agent runtime (default: ${RUNTIME_ENV} or openai)"
    )
    chat.add_argument("--model", default=None, help="model name for this turn")
    chat.set_defaults(func=cmd_chat)

    edit = sub.add_parser("edit", help="replace the scoping draft with your edited protocol")
    edit.add_argument("slug")
    edit.add_argument("checkpoint", help="scoping")
    edit.add_argument("file", help="the edited protocol (YAML, as printed by `show`)")
    edit.add_argument("--by", default=None, help="your id (default: $USER)")
    edit.set_defaults(func=cmd_edit)

    evaluation = sub.add_parser("eval", help="run the evaluation on the benchmark papers")
    evaluation.add_argument("--papers", required=True, help="folder of benchmark PDFs")
    evaluation.add_argument("--labels", required=True, help="provisional filter labels (YAML)")
    evaluation.add_argument("--slug", default="eval-benchmarks", help="new project slug")
    evaluation.add_argument("--runtime", default=None, help="agent runtime (default: openai)")
    evaluation.add_argument("--model", default=None, help="model name")
    evaluation.add_argument(
        "--out", default=None, help="result file (default eval/results/<date>-<slug>.json)"
    )
    evaluation.set_defaults(func=cmd_eval)

    export = sub.add_parser("export", help="write PRISMA counts and diagram, BibTeX and CSV")
    export.add_argument("slug")
    export.set_defaults(func=cmd_export)

    for name, item in NOT_YET.items():
        later = sub.add_parser(name, help=f"(not yet: arrives with {item})")
        later.add_argument("rest", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
        later.set_defaults(func=cmd_not_yet)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the exit status.

    Errors from the project (store, names, bundles, machine) are reported on stderr with
    :data:`EXIT_USER_ERROR`. Usage errors (unknown option, bad choice, missing argument) are
    argparse's: it prints the usage and raises ``SystemExit(2)``.
    """
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
    if args.command is None:
        parser.print_help(sys.stderr)
        return EXIT_USER_ERROR
    out = Output(sys.stdout, args.json)
    func: Command = args.func
    try:
        code = func(args, out)
    except (
        CliError,
        StoreError,
        InvalidNameError,
        UnknownBundleError,
        TransitionError,
        ProtocolError,
        BriefMissingError,
        DecisionError,
        AnswerError,
    ) as exc:
        sys.stderr.write(f"literate: {exc}\n")
        return EXIT_USER_ERROR
    if code == EXIT_OK:
        out.flush()
    return code
