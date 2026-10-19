"""The ``literate`` command line (SPEC §3.9).

``new``, ``status``, ``approve``, ``send-back``, ``show`` and ``edit`` work on a project folder
through :class:`~literate.core.flow.ProjectFlow`; ``run scoping`` runs the scoping agent on the
selected runtime. The CLI never writes a file itself and never imports a vendor SDK (runtimes are
built by :func:`~literate.runtime.select.make_runtime`). ``run`` for later checkpoints, ``chat``,
``export`` and ``eval`` are registered so the help is complete, and exit with :data:`EXIT_NOT_YET`
until their backlog items land. Output is plain text, one fact per line, or one JSON object with
``--json``.

Exit codes: 0 success; 1 the agent ran and its checkpoint failed; 2 a usage or user error (unknown
project, forbidden transition, bad name or file); 3 a command that is not implemented yet.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from literate import __version__
from literate.core.brief import BriefMissingError
from literate.core.flow import ProjectFlow
from literate.core.machine import StageMachine, TransitionError
from literate.core.paths import InvalidNameError, projects_root, validate_filename
from literate.core.protocol import ProtocolError, parse_question_list
from literate.core.review_types import REVIEW_TYPES, UnknownBundleError, bundle_names
from literate.core.stages import CHECKPOINTS, is_checkpoint
from literate.core.store import DocumentKind, ProjectStore, StoreError
from literate.ingest.upload import UploadError, upload_files
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.select import RUNTIME_ENV, make_runtime, runtime_name_from_env
from literate.stages.chat import HISTORY, chat_turn
from literate.stages.scoping import run_scoping

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USER_ERROR = 2
EXIT_NOT_YET = 3

NOT_YET: dict[str, str] = {
    "export": "H4-4 (exports)",
    "eval": "H4-5 (make eval)",
}
"""Commands in SPEC §3.9 that later backlog items deliver, and which item."""

RUN_LATER: dict[str, str] = {
    "gather.upload": "no agent: add papers with `literate upload`",
    "gather.search": "H2-4 (query agent)",
    "gather.snowball": "H2-6 (snowballing)",
    "filter": "H3-1 (filter agent)",
    "review": "H4-1 (Q&A review agent)",
    "synthesis": "H4-3 (synthesis agent)",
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
    if checkpoint == "project":
        settings = store.settings.model_dump()
        out.fact("name", store.meta.name)
        out.fact("review_type", store.meta.review_type)
        lines = "\n".join(f"  {key}: {_plain(value)}" for key, value in settings.items())
        out.fact("settings", settings, f"settings:\n{lines}")
        return EXIT_OK
    kind: DocumentKind = "protocol" if checkpoint == "scoping" else "brief"
    latest = store.read_latest(kind)
    if checkpoint != "scoping":
        out.fact(
            "note",
            f"{checkpoint} has no draft format yet; showing the latest brief",
            f"note: {checkpoint} has no draft format yet (arrives with its stage); "
            f"showing the latest brief",
        )
    if latest is None:
        out.fact("version", None, f"nothing to show: the project has no {kind} yet")
        return EXIT_OK
    version, text = latest
    out.fact("document", kind)
    out.fact("version", version)
    out.text(text)
    return EXIT_OK


def cmd_run(args: argparse.Namespace, out: Output) -> int:
    """Run the agent of a checkpoint (``scoping`` today) and report what it drafted."""
    checkpoint = _checkpoint(args.checkpoint)
    if checkpoint != "scoping":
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

    run_ = sub.add_parser("run", help="run a checkpoint's agent (scoping today)")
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
    run_.set_defaults(func=cmd_run)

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
    ) as exc:
        sys.stderr.write(f"literate: {exc}\n")
        return EXIT_USER_ERROR
    if code == EXIT_OK:
        out.flush()
    return code
