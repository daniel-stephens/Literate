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
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, TextIO, cast

import yaml

from literate import __version__
from literate.connectors.base import searching_enabled
from literate.core.amend import AmendError, amend_protocol
from literate.core.answers import (
    AnswerError,
)
from literate.core.brief import BriefMissingError
from literate.core.decisions import (
    MANUAL,
    DecisionError,
)
from literate.core.flow import ProjectFlow, require_searching
from literate.core.guide import GuideError, adopt_guide
from literate.core.holdout import accept_check
from literate.core.machine import StageMachine, TransitionError
from literate.core.model_changes import model_change_facts, model_change_lines, model_changes
from literate.core.paths import InvalidNameError, projects_root, validate_filename
from literate.core.prisma import Prisma2020
from literate.core.protocol import ProtocolError, parse_question_list
from literate.core.reporting import ReportingError, record_reporting, reporting_details
from literate.core.review_config import load_config, resolve_agent, review_budget, runtime_options
from literate.core.review_types import REVIEW_TYPES, UnknownBundleError, bundle_names
from literate.core.stages import CHECKPOINTS, is_checkpoint
from literate.core.store import ProjectStore, StoreError
from literate.core.store_api import Store
from literate.core.views import View, checkpoint_view, plain
from literate.eval_features import DEFAULT_MARGIN, DEFAULT_MODEL, run_features
from literate.eval_headtohead import DEFAULT_MAX_USD as H2H_MAX_USD
from literate.eval_headtohead import run_repeated, run_screen
from literate.eval_headtohead_extract import run_extract
from literate.eval_pdfs import run_pdf_eval
from literate.eval_replication import (
    DEFAULT_MAX_USD,
    DEFAULT_SAMPLE,
    REVIEWS,
    fetch_review,
    run_replication,
)
from literate.eval_search import run_search_evals
from literate.evaluation import (
    CLAIM_MARKS,
    EvalError,
    RuntimeFactory,
    load_claim_marks,
    run_eval,
    write_result,
)
from literate.export.report import export_all
from literate.ingest import ocr
from literate.ingest.imports import ImportRefusedError, SearchDetails, import_export
from literate.ingest.upload import UploadError, library_summary, submit_library, upload_files
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.select import RUNTIME_ENV, make_runtime, runtime_name_from_env
from literate.stages.chat import HISTORY, chat_turn
from literate.stages.criteria_trial import check_trial, try_criteria
from literate.stages.filter import check_rescreen, rescreen_with_guide, run_filter
from literate.stages.guide_agent import check_draft, draft_guide
from literate.stages.learning import check_round, start_next_round
from literate.stages.review import run_review
from literate.stages.scoping import run_scoping
from literate.stages.search import queries_ready, run_query_agent, run_searches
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
        self._lines.append(f"{key}: {plain(value)}" if line is None else line)

    def text(self, block: str) -> None:
        """A free-text block (a draft); in JSON mode it is the ``text`` field."""
        self._facts["text"] = block
        self._lines.append(block)

    def extend(self, view: View) -> None:
        """Add every fact and line of ``view``, in order."""
        self._facts.update(view.facts)
        self._lines.extend(view.lines)

    def flush(self) -> None:
        """Write everything collected."""
        if self._json:
            self._stream.write(
                json.dumps(self._facts, indent=2, sort_keys=True, default=str) + "\n"
            )
        else:
            self._stream.write("\n".join(self._lines) + "\n")


# ---- helpers -------------------------------------------------------------------------------------


def _root(args: argparse.Namespace) -> Path:
    return Path(args.projects_dir) if args.projects_dir else projects_root()


def _open(args: argparse.Namespace) -> Store:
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
    out.fact("path", store.location)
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
    out.fact(
        "checkpoints", list(machine.checkpoints), f"checkpoints: {' → '.join(machine.checkpoints)}"
    )
    out.fact("status", machine.status)
    out.fact("done", machine.is_done)
    out.fact("papers", len(store.list_papers()))
    out.fact("decisions", len(store.read("decisions")))
    out.fact("answers", len(store.read("answers")))
    costs = store.read("costs")
    spent = sum(c.usd for c in costs)
    out.fact("spent_usd", spent, f"spent_usd: {spent:.4f}")
    changes = model_changes(costs)
    out.fact(
        "model_changes",
        model_change_facts(costs),
        "model_changes: " + (" ".join(model_change_lines(changes)) if changes else "none"),
    )
    notes = machine.send_back_notes(machine.current_checkpoint)
    out.fact("send_back_notes", notes, f"send_back_notes: {len(notes)}")
    reason = machine.failure_reason()
    out.fact("failure_reason", reason, f"failure_reason: {reason or 'none'}")
    search = searching_enabled()
    out.fact("search", search, f"search: {'on' if search else 'off (papers are added by upload)'}")
    pending = [f"{key} {version}" for key, version in ProjectFlow(store).pending_merges()]
    out.fact(
        "failed_merges",
        pending,
        f"failed_merges: {', '.join(pending)} (retry with `literate merge`)"
        if pending
        else "failed_merges: none",
    )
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


def cmd_go_back(args: argparse.Namespace, out: Output) -> int:
    """Return the review to an earlier checkpoint; it awaits your review again."""
    store = _open(args)
    machine = StageMachine(store)
    machine.go_back(_checkpoint(args.checkpoint), args.note.strip(), by=_human(args))
    out.fact("checkpoint", machine.current_checkpoint)
    out.fact("status", machine.status)
    out.fact(
        "next",
        f"literate show {store.slug} {machine.current_checkpoint}, change it, then approve it",
    )
    return EXIT_OK


def cmd_show(args: argparse.Namespace, out: Output) -> int:
    """Print the latest draft for a checkpoint (:func:`~literate.core.views.checkpoint_view`)."""
    out.extend(checkpoint_view(_open(args), _checkpoint(args.checkpoint)))
    return EXIT_OK


def _run_snowball(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run gather.snowball``: the citation lookups, then the snowball agent's selection."""
    store = flow.store
    tracker, runtime, model = _runtime(args, store)
    outcome = run_snowball(flow, runtime, tracker, request=args.request or "", model=model)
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


def _run_synthesis(args: argparse.Namespace, out: Output, flow: ProjectFlow) -> int:
    """``run synthesis``: the synthesis agent drafts the report, then it is submitted."""
    store = flow.store
    tracker, runtime, model = _runtime(args, store)
    outcome = run_synthesis(flow, runtime, tracker, request=args.request or "", model=model)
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
    tracker, runtime, model = _runtime(args, store)
    outcome = run_review(
        flow,
        runtime,
        tracker,
        request=args.request or "",
        model=model,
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
    tracker, runtime, model = _runtime(args, store)
    outcome = run_filter(
        flow,
        runtime,
        tracker,
        request=args.request or "",
        model=model,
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
        _counts_line(outcome.counts),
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
    out.fact("checkpoint", "gather.search")
    if queries_ready(flow):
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
    tracker, runtime, model = _runtime(args, store)
    outcome = run_query_agent(flow, runtime, tracker, request=args.request or "", model=model)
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
    require_searching(checkpoint)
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
    tracker, runtime, model = _runtime(args, flow.store)
    existing = set(flow.store.list_files())  # an identical list already there is reused
    names = [n if n in existing else flow.store.add_file(n, data).name for n, data in lists]
    outcome = run_scoping(
        flow, runtime, tracker, question_files=names, request=args.request or "", model=model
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


def _question_lists(store: Store, paths: list[Path]) -> list[tuple[str, bytes]]:
    """Read, name-check and parse every question list before anything is written.

    Each list is stored as ``files/<its name>``. Two lists with the same name, or a list whose name
    is already taken in ``files/`` by different content, are refused: one would replace the other.
    Names are compared case-folded, since on a case-insensitive file system ``Q.txt`` and ``q.txt``
    are one file; a list may reuse an existing upload only under its exact name.
    """
    existing = {f.casefold(): f for f in store.list_files()}
    lists: list[tuple[str, bytes]] = []
    for path in paths:
        name = validate_filename(path.name)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise CliError(f"cannot read {path}: {exc.strerror or exc}") from exc
        parse_question_list(data, name)
        if any(name.casefold() == seen.casefold() for seen, _ in lists):
            raise CliError(f"two question lists are named {name!r} (ignoring case); rename one")
        stored = existing.get(name.casefold())
        if stored is not None and stored != name:
            raise CliError(f"files/{stored} differs from {name!r} only in case; rename your list")
        if stored is not None and store.read_file(name) != data:
            raise CliError(f"files/{name} already holds a different file; rename your list")
        lists.append((name, data))
    return lists


def _runtime(
    args: argparse.Namespace, store: Store
) -> tuple[CostTracker, AgentRuntime, str | None]:
    """The cost tracker, runtime and model of a run.

    ``--runtime`` and ``--model`` win; otherwise the review's ``config.yaml``, then
    ``$LITERATE_RUNTIME`` and the runtime's default model.
    """
    try:
        config = load_config(store)
        runtime_name, model = resolve_agent(config, args.runtime, args.model)
        name = runtime_name or runtime_name_from_env()
        tracker = CostTracker(store, budget_usd=review_budget(config))
    except ValueError as exc:  # unknown runtime name, bad LITERATE_BUDGET_USD, bad config.yaml
        raise CliError(str(exc)) from exc
    try:
        return tracker, make_runtime(name, tracker, **runtime_options(config, name, model)), model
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
    tracker, runtime, model = _runtime(args, flow.store)
    try:
        reply = chat_turn(flow, runtime, tracker, args.message, model=model)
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
    """Write the scoping protocol, or replace its draft, from the person's file (H1-12a)."""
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


def cmd_try_criteria(args: argparse.Namespace, out: Output) -> int:
    """Try the scoping draft's criteria on the library's papers, as a trial (H7-2a)."""
    flow = ProjectFlow(_open(args))
    check_trial(flow)  # refused before a runtime is built
    tracker, runtime, model = _runtime(args, flow.store)
    trial = try_criteria(flow, runtime, tracker, model=model)
    out.fact("protocol_version", trial.protocol_version)
    out.fact(
        "papers",
        [row.model_dump(mode="json") for row in trial.rows],
        "\n".join(
            f"- {row.paper_id}: "
            + (f"{row.decision} ({row.criterion}) {row.reason}" if row.decision else row.reason)
            for row in trial.rows
        )
        or "papers: none",
    )
    out.fact("stopped", trial.stopped, f"stopped: {trial.stopped or 'no'}")
    out.fact("cost_usd", trial.cost_usd, f"cost_usd: {trial.cost_usd:.4f}")
    return EXIT_OK


def cmd_draft_guide(args: argparse.Namespace, out: Output) -> int:
    """The guide agent drafts a screening guide from your screening; you adopt it (H3-4b)."""
    flow = ProjectFlow(_open(args))
    check_draft(flow)  # refused before a runtime is built
    tracker, runtime, model = _runtime(args, flow.store)
    outcome = draft_guide(flow, runtime, tracker, request=args.request or "", model=model)
    if not outcome.ok:
        out.fact("reason", outcome.reason)
        out.flush()
        sys.stderr.write(f"literate: the guide draft failed: {outcome.reason}\n")
        return EXIT_FAILED
    out.fact("guide_version", outcome.guide_version)
    out.fact("rules", outcome.rules)
    if outcome.notes:
        out.fact("notes", outcome.notes)
    out.fact(
        "next",
        f"literate adopt-guide {flow.store.slug} {outcome.guide_version}  (read it first: "
        f"protocol/screening-guide.v{outcome.guide_version:03d}.yaml)",
    )
    return EXIT_OK


def cmd_next_round(args: argparse.Namespace, out: Output) -> int:
    """Start the next active learning round: the agent tries a pool, the least sure are chosen."""
    flow = ProjectFlow(_open(args))
    check_round(flow)  # refused before a runtime is built
    tracker, runtime, model = _runtime(args, flow.store)
    outcome = start_next_round(flow, runtime, tracker, model=model)
    if not outcome.ok:
        out.fact("reason", outcome.reason)
        out.flush()
        sys.stderr.write(f"literate: the round did not start: {outcome.reason}\n")
        return EXIT_FAILED
    out.fact("round", outcome.round)
    out.fact("tried", outcome.tried)
    out.fact("picked", list(outcome.picked))
    if outcome.stopped:
        out.fact("stopped", outcome.stopped)
    out.fact("next", f"label them: literate decide {flow.store.slug} <paper> … (filter)")
    return EXIT_OK


def cmd_rescreen(args: argparse.Namespace, out: Output) -> int:
    """Re-screen the agent's own decisions made under an older guide (H3-7)."""
    flow = ProjectFlow(_open(args))
    by = _human(args)
    stale = check_rescreen(flow, by)  # refused before a runtime is built
    tracker, runtime, model = _runtime(args, flow.store)
    outcome = rescreen_with_guide(flow, runtime, tracker, by, model=model)
    out.fact("stale", len(stale))
    out.fact("rescreened", outcome.screened)
    out.fact("status", flow.machine.status)
    if not outcome.ok:
        out.fact("reason", outcome.reason)
        out.flush()
        sys.stderr.write(f"literate: the re-screen stopped: {outcome.reason}\n")
        return EXIT_FAILED
    out.fact("counts", outcome.counts, _counts_line(outcome.counts))
    return EXIT_OK


def cmd_accept_check(args: argparse.Namespace, out: Output) -> int:
    """Go ahead after a failed blind check, with a reason the checklist reports (H3-6)."""
    store = _open(args)
    try:
        check = accept_check(store, args.reason, by=_human(args))
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    out.fact("accepted", check.accepted)
    out.fact("kappa", check.kappa)
    out.fact("next", f"literate run {store.slug} filter  (screens the rest)")
    return EXIT_OK


def cmd_adopt_guide(args: argparse.Namespace, out: Output) -> int:
    """Adopt a screening guide version; the filter agent reads it from then on."""
    store = _open(args)
    guide = adopt_guide(store, args.version, by=_human(args))
    out.fact("adopted", args.version)
    out.fact("rules", len(guide.rules))
    return EXIT_OK


def cmd_amend(args: argparse.Namespace, out: Output) -> int:
    """Amend the adopted protocol with the person's edited file and a reason (after scoping)."""
    by = _human(args)
    path = Path(args.file)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read {path}: {exc}") from exc
    flow = ProjectFlow(_open(args))
    amendment = amend_protocol(flow, text, args.reason, by=by)
    out.fact("amended", f"v{amendment.from_version} -> v{amendment.version}")
    out.fact("protocol_version", amendment.version)
    out.fact("changes", amendment.changes.model_dump(mode="json"))
    out.fact("went_back_to", amendment.went_back_to)
    out.fact("checkpoint", flow.machine.current_checkpoint)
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
    if args.note is not None and args.file is not None:
        raise CliError("--note goes with one paper, not --file")
    flow = ProjectFlow(_open(args))
    notes = [str(args.note)] if args.note is not None else None
    decisions = flow.decide(rows, by=by, notes=notes)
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
    """Submit ``filter`` or ``review`` done by people alone (the manual path), or
    ``gather.upload`` with the papers already in the library."""
    checkpoint = _checkpoint(args.checkpoint)
    if checkpoint not in ("filter", "review", "gather.upload"):
        raise CliError(
            "only filter, review and gather.upload can be submitted by hand; "
            f"{checkpoint} is submitted by its run"
        )
    flow = ProjectFlow(_open(args))
    if checkpoint == "gather.upload":
        try:
            report = submit_library(flow, by=_human(args))
        except UploadError as exc:
            raise CliError(str(exc)) from exc
        summary = library_summary(report.library_size)
    elif checkpoint == "filter":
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
    """Write the PRISMA counts and diagram, BibTeX and the CSV tables under ``reports/``."""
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
    if isinstance(counts, Prisma2020):
        out.fact("prisma", counts.model_dump(mode="json"), _prisma_2020_line(counts))
        return EXIT_OK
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


def _prisma_2020_line(counts: Prisma2020) -> str:
    """The PRISMA 2020 flow in a few lines (H8-7); both columns added together."""
    cols = (counts.databases_and_registers, counts.other_methods)
    reasons: dict[str, int] = {}
    for c in cols:
        for reason, n in c.reports_excluded_by_reason.items():
            reasons[reason] = reasons.get(reason, 0) + n
    why = ", ".join(f"{r}: {n}" for r, n in sorted(reasons.items()))
    return (
        f"identified: {counts.records_from_databases} from databases, "
        f"{counts.records_from_registers} from registers, {counts.records_uploaded} uploaded, "
        f"{counts.records_from_citation_searching} from citation searching; "
        f"{counts.duplicates_removed} duplicates removed\n"
        f"records screened: {sum(c.records_screened for c in cols)}; "
        f"excluded: {sum(c.records_excluded for c in cols)}\n"
        f"reports sought: {sum(c.reports_sought for c in cols)}; "
        f"not retrieved: {sum(c.reports_not_retrieved for c in cols)}; "
        f"assessed: {sum(c.reports_assessed for c in cols)}; "
        f"excluded: {sum(c.reports_excluded for c in cols)}" + (f" ({why})" if why else "") + "\n"
        f"included: {counts.studies_included} studies in "
        f"{counts.reports_of_included_studies} reports"
    )


def cmd_merge(args: argparse.Namespace, out: Output) -> int:
    """Retry library merges that failed after an approval (``papers.failed``)."""
    flow = ProjectFlow(_open(args))
    outcomes = flow.retry_merges(by=_human(args))
    rows = [{"key": key, "version": version, "merged": ok} for key, version, ok in outcomes]
    out.fact(
        "merges",
        rows,
        "\n".join(
            f"{key.replace('_', ' ')} {version}: "
            + ("merged" if ok else "failed again (see events.jsonl)")
            for key, version, ok in outcomes
        )
        or "no failed merges to retry",
    )
    if all(ok for _, _, ok in outcomes):
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    sys.stderr.write("literate: a merge failed again; the error is in events.jsonl\n")
    return EXIT_FAILED


def cmd_eval(args: argparse.Namespace, out: Output) -> int:
    """Run the evaluation on the benchmark PDFs and write the metrics as JSON (SPEC §6)."""
    pdfs, runtime_for, preflight = _eval_inputs(args)
    try:
        marks = load_claim_marks(Path(args.claims)) if args.claims else CLAIM_MARKS
        result = run_eval(
            _root(args),
            pdfs,
            Path(args.labels),
            runtime_for,
            slug=args.slug,
            model=args.model,
            preflight=preflight,
            protocol=Path(args.protocol) if args.protocol else None,
            claim_marks=marks,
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
    claims = result.claims
    for key in (
        "unfound_quote_rate",
        "unfound_quotes_passed",
        "unquoted_claim_rate",
        "unquoted_claims_passed",
        "claims_reason",
    ):
        out.fact(key, None if claims is None else getattr(claims, key))
    return EXIT_OK if result.stopped is None else EXIT_FAILED


def cmd_eval_pdfs(args: argparse.Namespace, out: Output) -> int:
    """Run the difficult-PDF eval (offline) and write its result as JSON (SPEC §6, H13-13c).
    Exit 1 when a file that was read fails its mark."""
    result = run_pdf_eval(ocr.reader())
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-pdfs.json")
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    for score in result.files:
        said = score.skipped or f"similarity {score.similarity}, order kept {score.order_kept}"
        out.fact(score.name, score.model_dump(exclude={"text"}), f"{score.name}: {said}")
    out.fact("passed", result.passed)
    if result.passed:
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


def _eval_inputs(
    args: argparse.Namespace,
) -> tuple[list[Path], RuntimeFactory, Callable[[], None]]:
    """The eval's PDFs (``--papers``), its runtime factory (``--runtime``) and a preflight that
    builds the runtime once, before anything is written."""
    folder = Path(args.papers)
    pdfs = sorted(folder.glob("*.pdf")) if folder.is_dir() else []
    if not pdfs:
        raise CliError(f"no PDFs in {folder}")
    return (pdfs, *_runtimes(args))


def _runtimes(args: argparse.Namespace) -> tuple[RuntimeFactory, Callable[[], None]]:
    """The runtime factory of ``--runtime`` and a preflight that builds it once."""
    name = args.runtime or runtime_name_from_env()

    def runtime_for(tracker: CostTracker) -> AgentRuntime:
        try:
            return make_runtime(name, tracker)
        except (ValueError, RuntimeConfigError) as exc:
            raise CliError(f"cannot start the {name} runtime: {exc}") from exc

    def preflight() -> None:  # the adapters only keep the tracker when built
        runtime_for(cast(CostTracker, None))

    return runtime_for, preflight


def cmd_eval_features(args: argparse.Namespace, out: Output) -> int:
    """Run the H13 feature evals (planted instructions, the model check, the cost estimate) and
    write their result as JSON (SPEC §6). Exit 1 when the run stopped or a section failed."""
    pdfs, runtime_for, preflight = _eval_inputs(args)
    try:
        result = run_features(
            _root(args),
            pdfs,
            Path(args.labels),
            Path(args.protocol),
            runtime_for,
            slug=args.slug,
            model=args.model,
            seed=args.seed,
            margin=args.margin,
            preflight=preflight,
        )
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-{args.slug}.json")  # one file per run
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    out.fact("stopped", result.stopped)
    planted = result.planted
    checked = result.model_check
    out.fact("planted_changed", None if planted is None else len(planted.changed))
    out.fact("planted_followed", None if planted is None else len(planted.followed))
    out.fact("planted_noise", None if planted is None else len(planted.noise))
    out.fact("planted_passed", None if planted is None else planted.passed)
    out.fact("good_kappa", None if checked is None else checked.good.kappa)
    out.fact("weak_kappa", None if checked is None else checked.weak.kappa)
    out.fact("model_check_passed", None if checked is None else checked.passed)
    out.fact("cost_passed", result.cost_passed)
    out.fact("total_cost_usd", result.total_cost_usd)
    verdicts = [planted and planted.passed, checked and checked.passed, result.cost_passed]
    if result.stopped is None and all(verdicts):
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


def cmd_eval_search(args: argparse.Namespace, out: Output) -> int:
    """Run the query-agent and gap-analysis evals and write their result as JSON (SPEC §6).
    Exit 1 when the run stopped, the left-out perspective was not named or the gap not found."""
    pdfs, runtime_for, preflight = _eval_inputs(args)
    try:
        result = run_search_evals(
            _root(args),
            pdfs,
            Path(args.labels),
            Path(args.protocol),
            Path(args.topic),
            runtime_for,
            slug=args.slug,
            model=args.model,
            seed=args.seed,
            preflight=preflight,
        )
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-{args.slug}.json")
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    query, gaps = result.query, result.gaps
    out.fact("result", str(target))
    out.fact("stopped", result.stopped)
    out.fact("perspective_named", None if query is None else query.perspective_named)
    out.fact("recall", None if query is None else query.recall)
    out.fact("left_out_recall", None if query is None else query.left_out_recall)
    out.fact("gap_found", None if gaps is None else gaps.gap_found)
    out.fact("false_gaps", None if gaps is None else len(gaps.false_gaps))
    out.fact("total_cost_usd", result.total_cost_usd)
    if result.stopped is None and query and query.perspective_named and gaps and gaps.gap_found:
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


def cmd_eval_replication(args: argparse.Namespace, out: Output) -> int:
    """Run the replication eval on published reviews (SPEC §6) and write its result as JSON; with
    ``--fetch``, only fetch the reviews' records. Exit 1 when the run stopped."""
    folder, keys = Path(args.folder), [k for k in args.reviews.split(",") if k]
    try:
        if args.fetch:
            for key in keys:
                out.fact(key, str(fetch_review(key, folder)))
            return EXIT_OK
        runtime_for, preflight = _runtimes(args)
        result = run_replication(
            _root(args), folder, keys, runtime_for, slug=args.slug, model=args.model,
            seed=args.seed, sample=args.sample, max_usd=args.max_usd, preflight=preflight,
        )  # fmt: skip
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-{args.slug}.json")
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    out.fact("stopped", result.stopped)
    for review in result.reviews:
        out.fact(review.key, review.shares.model_dump())
        out.fact(f"{review.key}_matched", review.matched)
        unjudged = None if review.unjudged is None else len(review.unjudged)
        out.fact(f"{review.key}_unjudged", unjudged)  # None: the budget stopped the screening
    out.fact("estimate_high_usd", result.estimate_high_usd)
    out.fact("total_cost_usd", result.total_cost_usd)
    if result.stopped is None:
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


def cmd_eval_headtohead(args: argparse.Namespace, out: Output) -> int:
    """Run the head-to-head eval's ``screen`` or ``extract`` mode on a published review's answer
    key (SPEC §6) and write its result as JSON. Exit 1 when the run stopped."""
    if args.mode == "judge":
        return _eval_headtohead_judge(args, out)
    if args.papers is None:
        raise CliError(f"{args.mode} needs --papers, the folder of the key's PDFs")
    if args.mode == "extract":
        return _eval_headtohead_extract(args, out)
    if args.repeats != 1:
        return _eval_headtohead_repeated(args, out)
    try:
        runtime_for, preflight = _runtimes(args)
        result = run_screen(
            _root(args), Path(args.key), Path(args.papers), runtime_for, slug=args.slug,
            model=args.model, max_usd=args.max_usd, preflight=preflight,
        )  # fmt: skip
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-{args.slug}.json")
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    out.fact("reached", result.reached)
    out.fact("stopped", result.stopped)
    for stage, scores in result.screening.model_dump().items():
        keep = ("tp", "fn", "fp", "tn", "undecided", "recall", "specificity", "kappa")
        out.fact(stage, None if scores is None else {k: scores[k] for k in keep})
    out.fact("estimate_high_usd", result.estimate_high_usd)
    out.fact("total_cost_usd", result.total_cost_usd)
    if result.stopped is None:
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


def _eval_headtohead_judge(args: argparse.Namespace, out: Output) -> int:
    """``eval-headtohead judge --result R``: the independent judge on a screen or extract result
    (#927). Without the judge's CLI every measure says not measured, and the command still
    writes the report (exit 0)."""
    from literate.eval_headtohead import HeadToHeadResult
    from literate.eval_headtohead_extract import ExtractResult
    from literate.eval_judge_run import (
        JUDGE_CLI,
        JudgeReport,
        claude_judge,
        judge_extract,
        judge_screen,
    )

    if args.result is None:
        raise CliError("judge needs --result, a head-to-head result file")
    source = Path(args.result)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CliError(f"cannot read {source}: {exc}") from exc
    if not isinstance(raw, dict):
        raise CliError(f"{source} is not a screen or extract result")
    judge = claude_judge()
    try:
        if raw.get("mode") == "extract":
            measures = judge_extract(ExtractResult.model_validate(raw), Path(args.key), judge)
        elif raw.get("mode") == "screen" and args.papers is not None:
            result = HeadToHeadResult.model_validate(raw)
            measures = judge_screen(result, Path(args.key), Path(args.papers), _root(args), judge)
        elif raw.get("mode") == "screen":
            raise CliError("judging a screen result needs --papers, the folder of the key's PDFs")
        else:
            raise CliError(f"{source} is not a screen or extract result")
    except (EvalError, ValueError) as exc:
        raise CliError(str(exc)) from exc
    report = JudgeReport(
        result=str(source), judge=JUDGE_CLI if judge else "none", measures=measures
    )
    target = Path(args.out or source.with_suffix(".judged.json"))
    try:
        write_result(report, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    for name, m in measures.items():
        out.fact(name, m.not_measured if m.not_measured else m.value)
    return EXIT_OK


def _eval_headtohead_extract(args: argparse.Namespace, out: Output) -> int:
    """``eval-headtohead extract``: the review's included papers through review and synthesis,
    the answers scored against the key's ``extraction.yaml`` (#926). Exit 1 when the run
    stopped."""
    if args.repeats != 1:
        raise CliError("--repeats is for screen only")
    try:
        runtime_for, preflight = _runtimes(args)
        result = run_extract(
            _root(args), Path(args.key), Path(args.papers), runtime_for, slug=args.slug,
            model=args.model, max_usd=args.max_usd, preflight=preflight,
        )  # fmt: skip
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-{args.slug}.json")
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    out.fact("reached", result.reached)
    out.fact("stopped", result.stopped)
    out.fact("papers_answered", f"{result.papers_answered} of {result.papers}")
    s = result.extraction
    out.fact("coded_accuracy", None if s is None else s.coded_accuracy)
    out.fact("coded_elements", None if s is None else s.coded_elements)
    out.fact("to_judge", None if s is None else sum(j.answer is not None for j in s.judge))
    q = result.quotes
    out.fact("quotes_verified_rate", None if q is None else q.verified_rate)
    out.fact("estimate_high_usd", result.estimate_high_usd)
    out.fact("total_cost_usd", result.total_cost_usd)
    if result.stopped is None:
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


def _eval_headtohead_repeated(args: argparse.Namespace, out: Output) -> int:
    """``eval-headtohead --repeats N``: N runs and each measure's mean and range (#925). Exit 1
    when any run stopped."""
    try:
        runtime_for, preflight = _runtimes(args)
        result = run_repeated(
            _root(args), Path(args.key), Path(args.papers), runtime_for, repeats=args.repeats,
            slug=args.slug, model=args.model, max_usd=args.max_usd, preflight=preflight,
        )  # fmt: skip
    except EvalError as exc:
        raise CliError(str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    target = Path(args.out or f"eval/results/{stamp}-{args.slug}.json")
    try:
        write_result(result, target)
    except OSError as exc:
        raise CliError(f"cannot write {target}: {exc.strerror or exc}") from exc
    out.fact("result", str(target))
    out.fact("stopped", result.stopped)
    out.fact("runs_stopped", [r.stopped for r in result.runs])
    for stage, measures in result.spread.items():
        out.fact(stage, {m: s.model_dump() for m, s in measures.items()})
    out.fact("total_cost_usd", result.total_cost_usd)
    if result.stopped is None and all(r.stopped is None for r in result.runs):
        return EXIT_OK
    out.flush()  # the facts are the report of a failed run; main does not flush for exit 1
    return EXIT_FAILED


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


def cmd_import(args: argparse.Namespace, out: Output) -> int:
    """Import a database export (RIS, MEDLINE .nbib, BibTeX or CSV) as a search record (H8-2)."""
    flow = ProjectFlow(_open(args))
    path = Path(args.file)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CliError(f"cannot read {path}: {exc.strerror or exc}") from exc
    try:
        searched_on = date.fromisoformat(args.date)
    except ValueError as exc:
        raise CliError(f"--date must be YYYY-MM-DD, got {args.date!r}") from exc
    details = SearchDetails(
        source=args.source,
        query=args.query,
        searched_on=searched_on,
        platform=args.platform,
        limits=args.limits,
        filters=args.filters,
        source_type=args.source_type,
    )
    try:
        report = import_export(flow, path.name, data, details, by=_human(args))
    except (ImportRefusedError, UploadError) as exc:
        raise CliError(str(exc)) from exc
    out.fact("run_id", report.run_id)
    out.fact("records_in_file", report.records_in_file)
    out.fact("added", report.added)
    out.fact(
        "duplicates",
        report.duplicates,
        f"duplicates: {report.duplicates} ({report.within_file_duplicates} within the file)",
    )
    out.fact("library_size", report.library_size)
    out.fact("checkpoint", flow.machine.current_checkpoint)
    out.fact("status", flow.machine.status)
    out.fact("next", f"literate show {flow.store.slug} gather.upload, then approve it")
    return EXIT_OK


def cmd_reporting(args: argparse.Namespace, out: Output) -> int:
    """Show the registration, funding and competing interests; with ``--not-registered`` record
    that the review is not registered (PRISMA 2020 item 24a), keeping the other details."""
    store = _open(args)
    meta = store.meta
    if args.not_registered:
        try:
            meta = record_reporting(
                store,
                registration=None,
                not_registered=True,
                funding=meta.funding,
                competing_interests=meta.competing_interests,
                by=_human(args),
            )
        except ReportingError as exc:
            raise CliError(str(exc)) from exc
    for key, value in reporting_details(meta).items():
        out.fact(key, value)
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

    go_back = sub.add_parser("go-back", help="return the review to an earlier checkpoint")
    go_back.add_argument("slug")
    go_back.add_argument("checkpoint", help="the earlier checkpoint, e.g. gather.upload")
    go_back.add_argument("--note", default="", help="why (kept in the record)")
    go_back.add_argument("--by", default=None, help="your id (default: $USER)")
    go_back.set_defaults(func=cmd_go_back)

    reporting = sub.add_parser(
        "reporting", help="show the registration, funding and competing interests on record"
    )
    reporting.add_argument("slug")
    reporting.add_argument(
        "--not-registered",
        action="store_true",
        help="record that the review is not registered (replaces a recorded registration)",
    )
    reporting.add_argument("--by", default=None, help="your id (default: $USER)")
    reporting.set_defaults(func=cmd_reporting)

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
    decide.add_argument(
        "--note", default=None, help="your own thinking on the paper, for the screening guide"
    )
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

    submit = sub.add_parser(
        "submit", help="submit filter or review done by people alone, or the library as it is"
    )
    submit.add_argument("slug")
    submit.add_argument("checkpoint", help="filter, review or gather.upload")
    submit.add_argument("--by", default=None, help="your id (default: $USER)")
    submit.set_defaults(func=cmd_submit)

    upload = sub.add_parser("upload", help="add PDFs to the library (drives gather.upload)")
    upload.add_argument("slug")
    upload.add_argument("files", nargs="+", metavar="FILE", help="PDF files to add")
    upload.add_argument("--by", default=None, help="your id (default: $USER)")
    upload.set_defaults(func=cmd_upload)

    imp = sub.add_parser(
        "import",
        help="import a database export (RIS, .nbib, BibTeX, CSV) as a search record",
    )
    imp.add_argument("slug")
    imp.add_argument("file", help="the export file the database gave you")
    imp.add_argument("--source", required=True, help="the source searched, e.g. Scopus")
    imp.add_argument("--query", required=True, help="the query exactly as you ran it")
    imp.add_argument("--date", required=True, help="the date you ran the search (YYYY-MM-DD)")
    imp.add_argument("--platform", default=None, help="the interface, e.g. Ovid")
    imp.add_argument("--limits", default=None, help="limits applied, e.g. years or languages")
    imp.add_argument("--filters", default=None, help="search filters applied")
    imp.add_argument(
        "--source-type",
        default="database",
        choices=("database", "register", "website", "other"),
        help="what kind of source it is (default: database)",
    )
    imp.add_argument("--by", default=None, help="your id (default: $USER)")
    imp.set_defaults(func=cmd_import)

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

    edit = sub.add_parser(
        "edit", help="write the scoping protocol, or replace its draft with your edit"
    )
    edit.add_argument("slug")
    edit.add_argument("checkpoint", help="scoping")
    edit.add_argument("file", help="the edited protocol (YAML, as printed by `show`)")
    edit.add_argument("--by", default=None, help="your id (default: $USER)")
    edit.set_defaults(func=cmd_edit)

    guide = sub.add_parser(
        "draft-guide", help="the guide agent drafts a screening guide from your decisions (filter)"
    )
    guide.add_argument("slug")
    guide.add_argument("--request", default=None, help="what the agent should attend to")
    guide.add_argument("--runtime", default=None, help="runtime for this draft")
    guide.add_argument("--model", default=None, help="model name for this draft")
    guide.set_defaults(func=cmd_draft_guide)

    rounds = sub.add_parser(
        "next-round", help="choose the next 5 calibration papers where the agent is least sure"
    )
    rounds.add_argument("slug")
    rounds.add_argument("--runtime", default=None, help="runtime for this round")
    rounds.add_argument("--model", default=None, help="model name for this round")
    rounds.set_defaults(func=cmd_next_round)

    rescreen = sub.add_parser(
        "rescreen", help="re-screen the agent's decisions made under an older guide (filter)"
    )
    rescreen.add_argument("slug")
    rescreen.add_argument("--by", default=None, help="your id (default: $USER)")
    rescreen.add_argument("--runtime", default=None, help="runtime for this re-screen")
    rescreen.add_argument("--model", default=None, help="model name for this re-screen")
    rescreen.set_defaults(func=cmd_rescreen)

    accept = sub.add_parser(
        "accept-check", help="go ahead after a failed blind check, with a reason (filter)"
    )
    accept.add_argument("slug")
    accept.add_argument("--reason", required=True, help="why you go ahead (in the checklist)")
    accept.add_argument("--by", default=None, help="your id (default: $USER)")
    accept.set_defaults(func=cmd_accept_check)

    adopt = sub.add_parser("adopt-guide", help="adopt a screening guide version (filter)")
    adopt.add_argument("slug")
    adopt.add_argument("version", type=int, help="the guide version to adopt")
    adopt.add_argument("--by", default=None, help="your id (default: $USER)")
    adopt.set_defaults(func=cmd_adopt_guide)

    trial = sub.add_parser(
        "try-criteria",
        help="try the scoping draft's criteria on your uploaded papers (records no decision)",
    )
    trial.add_argument("slug")
    trial.add_argument("--runtime", default=None, help="runtime for this trial")
    trial.add_argument("--model", default=None, help="model name for this trial")
    trial.set_defaults(func=cmd_try_criteria)

    amend = sub.add_parser(
        "amend", help="amend the adopted protocol after scoping is approved, with a reason"
    )
    amend.add_argument("slug")
    amend.add_argument("file", help="the amended protocol (YAML, as printed by `show … scoping`)")
    amend.add_argument("--reason", required=True, help="why the protocol changes (recorded)")
    amend.add_argument("--by", default=None, help="your id (default: $USER)")
    amend.set_defaults(func=cmd_amend)

    evaluation = sub.add_parser("eval", help="run the evaluation on the benchmark papers")
    evaluation.add_argument("--papers", required=True, help="folder of benchmark PDFs")
    evaluation.add_argument("--labels", required=True, help="provisional filter labels (YAML)")
    evaluation.add_argument(
        "--protocol",
        default=None,
        help="a protocol (YAML) to screen and review against instead of the scoping draft",
    )
    evaluation.add_argument("--slug", default="eval-benchmarks", help="new project slug")
    evaluation.add_argument("--runtime", default=None, help="agent runtime (default: openai)")
    evaluation.add_argument("--model", default=None, help="model name")
    evaluation.add_argument(
        "--claims", default=None, help="unsupported-claims pass marks (YAML; eval/claims.yaml)"
    )
    evaluation.add_argument(
        "--out", default=None, help="result file (default eval/results/<date>-<slug>.json)"
    )
    evaluation.set_defaults(func=cmd_eval)

    pdf_eval = sub.add_parser(
        "eval-pdfs", help="evaluate extraction of a scan, two columns and a table (offline)"
    )
    pdf_eval.add_argument(
        "--out", default=None, help="result file (default eval/results/<date>-pdfs.json)"
    )
    pdf_eval.set_defaults(func=cmd_eval_pdfs)

    features = sub.add_parser(
        "eval-features",
        help="evaluate planted instructions, the model check and the cost estimate (live)",
    )
    features.add_argument("--papers", required=True, help="folder of benchmark PDFs")
    features.add_argument("--labels", required=True, help="provisional filter labels (YAML)")
    features.add_argument("--protocol", required=True, help="the protocol to screen against")
    features.add_argument("--slug", default="eval-features", help="new project slug")
    features.add_argument("--runtime", default=None, help="agent runtime (default: openai)")
    features.add_argument("--model", default=DEFAULT_MODEL, help=f"model (default {DEFAULT_MODEL})")
    features.add_argument("--seed", type=int, default=0, help="seed for the placements and coins")
    features.add_argument(
        "--margin",
        type=float,
        default=DEFAULT_MARGIN,
        help=f"kappa margin over the weak model (default {DEFAULT_MARGIN})",
    )
    features.add_argument(
        "--out", default=None, help="result file (default eval/results/<date>-features.json)"
    )
    features.set_defaults(func=cmd_eval_features)

    search = sub.add_parser(
        "eval-search", help="evaluate the query agent and the gap analysis (live)"
    )
    search.add_argument("--papers", required=True, help="folder of benchmark PDFs")
    search.add_argument("--labels", required=True, help="provisional filter labels (YAML)")
    search.add_argument("--protocol", required=True, help="the protocol the agents read")
    search.add_argument("--topic", default="eval/search.yaml", help="the topic left out (YAML)")
    search.add_argument("--slug", default="eval-search", help="prefix of the new projects' slugs")
    search.add_argument("--runtime", default=None, help="agent runtime (default: openai)")
    search.add_argument("--model", default=DEFAULT_MODEL, help=f"model (default {DEFAULT_MODEL})")
    search.add_argument("--seed", type=int, default=0, help="seed of the agents' runs")
    search.add_argument(
        "--out", default=None, help="result file (default eval/results/<date>-<slug>.json)"
    )
    search.set_defaults(func=cmd_eval_search)

    rep = sub.add_parser("eval-replication", help="replicate published reviews (live)")
    rep.add_argument("--reviews", default=",".join(REVIEWS), help="comma-separated SYNERGY keys")
    rep.add_argument("--folder", default="eval/replication", help="reviews' YAML and records")
    rep.add_argument("--fetch", action="store_true", help="only fetch the records (network)")
    rep.add_argument("--slug", default="eval-replication", help="prefix of the new projects")
    rep.add_argument("--runtime", default=None, help="agent runtime (default: openai)")
    rep.add_argument("--model", default=DEFAULT_MODEL, help=f"model (default {DEFAULT_MODEL})")
    rep.add_argument("--seed", type=int, default=0, help="seed of the sample and the agents")
    rep.add_argument("--sample", type=int, default=DEFAULT_SAMPLE, help="excluded records screened")
    rep.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD, help="refuse above this")
    rep.add_argument("--out", default=None, help="result file (default eval/results/…)")
    rep.set_defaults(func=cmd_eval_replication)

    h2h = sub.add_parser("eval-headtohead", help="head to head on a published review (live)")
    h2h.add_argument(
        "mode",
        choices=["screen", "extract", "judge"],
        help="screen: title/abstract and full text; extract: review and synthesis; "
        "judge: the independent judge on a result (--result)",
    )
    h2h.add_argument("--key", required=True, help="the answer key, eval/headtohead/<review>")
    h2h.add_argument("--papers", default=None, help="the folder of the key's PDFs")
    h2h.add_argument("--result", default=None, help="judge: the result file to judge")
    h2h.add_argument("--slug", default="eval-headtohead", help="the new project's slug")
    h2h.add_argument("--runtime", default=None, help="agent runtime (default: openai)")
    h2h.add_argument("--model", default=DEFAULT_MODEL, help=f"model (default {DEFAULT_MODEL})")
    h2h.add_argument("--max-usd", type=float, default=H2H_MAX_USD, help="refuse above this")
    h2h.add_argument("--out", default=None, help="result file (default eval/results/…)")
    h2h.add_argument("--repeats", type=int, default=1, help="runs, with each measure's spread")
    h2h.set_defaults(func=cmd_eval_headtohead)

    export = sub.add_parser(
        "export",
        help="write PRISMA counts and diagram, BibTeX, and the library, screening, charting CSVs",
    )
    export.add_argument("slug")
    export.set_defaults(func=cmd_export)

    merge = sub.add_parser("merge", help="retry adding papers whose merge failed after approval")
    merge.add_argument("slug")
    merge.add_argument("--by", default=None, help="your id (default: $USER)")
    merge.set_defaults(func=cmd_merge)

    for name, item in NOT_YET.items():
        later = sub.add_parser(name, help=f"(not yet: arrives with {item})")
        later.add_argument("rest", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
        later.set_defaults(func=cmd_not_yet)
    return parser


def _counts_line(counts: dict[str, int]) -> str:
    """A screening run's counts as text; a two-reviewer review's run carries none (#415)."""
    shown = ", ".join(f"{n} {k}" for k, n in counts.items())
    return "counts: " + (shown or "not shown in a two-reviewer review")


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
        AmendError,
        GuideError,
    ) as exc:
        sys.stderr.write(f"literate: {exc}\n")
        return EXIT_USER_ERROR
    if code == EXIT_OK:
        out.flush()
    return code
