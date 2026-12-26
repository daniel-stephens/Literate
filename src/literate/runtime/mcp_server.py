"""An MCP server exposing one checkpoint's stage tools (SPEC §3.4, backlog H5-5).

:func:`stage_server` wraps a :class:`~literate.tools.registry.StageTools` executor: it lists the
checkpoint's allowed, registered tools plus ``submit_output`` (its parameters are the stage's output
schema) and runs every call through the executor, so the allowlist, the argument checks and the
``tool.call`` audit events are the same as for the in-process runtimes. A refused or failing call is
an MCP error result, never a crash. The first valid ``submit_output`` goes to ``on_submit``; later
ones are refused. A submission that fails the schema (or the optional ``output_rules``, which are
checked but not listed to the client) is answered with the reason and goes to
``on_reject``; after ``MAX_CORRECTIONS + 1`` of them, further submissions are refused.

Run as ``python -m literate.runtime.mcp_server --project DIR --checkpoint C --by ID --schema FILE
--output FILE`` for an agent CLI that speaks MCP over stdio: the submitted output is written to
``--output`` as JSON and the latest rejection's reason to :func:`rejected_path` of it, the only
files this module writes (its parent process names them).
"""

from __future__ import annotations

import argparse
import json
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from literate.core.store import ProjectStore
from literate.runtime.base import (
    MAX_CORRECTIONS,
    SUBMIT_TOOL,
    ToolCall,
    check_submission,
    no_more_corrections,
    rejection,
)
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext

SUBMIT_DESCRIPTION = (
    "Submit the stage's final output. Its arguments are the output itself, following the schema."
)


def stage_server(
    tools: StageTools,
    output_schema: dict[str, Any] | None,
    on_submit: Callable[[dict[str, Any]], None],
    on_reject: Callable[[str], None] | None = None,
    output_rules: dict[str, Any] | None = None,
) -> Server:
    """An MCP server offering ``tools`` and ``submit_output`` (see the module doc)."""
    server: Server = Server("literate")
    schema = output_schema or {"type": "object"}
    submitted: list[bool] = []  # the first valid submission stands
    rejected: list[str] = []

    @server.list_tools()  # type: ignore[untyped-decorator, no-untyped-call]
    async def list_tools() -> list[types.Tool]:
        listed = [
            types.Tool(name=s.name, description=s.description, inputSchema=s.parameters)
            for s in tools.specs()
        ]
        listed.append(
            types.Tool(name=SUBMIT_TOOL, description=SUBMIT_DESCRIPTION, inputSchema=schema)
        )
        return listed

    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]  # executor and schema validate
    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        if name == SUBMIT_TOOL:
            if submitted:
                return _error("the output was already submitted; the first submission stands")
            if len(rejected) > MAX_CORRECTIONS:
                return _error(no_more_corrections(len(rejected)))
            problem = check_submission(arguments, schema, output_rules)
            if problem is not None:
                rejected.append(problem)
                if on_reject is not None:
                    on_reject(problem)
                return _error(rejection(problem))
            submitted.append(True)
            on_submit(arguments)
            return [types.TextContent(type="text", text="submitted")]
        call = ToolCall(id=f"mcp-{uuid.uuid4().hex[:12]}", name=name, arguments=arguments or {})
        result = await anyio.to_thread.run_sync(tools.call, call)  # a slow tool must not block
        if result.error is not None:
            return _error(result.error)
        return [types.TextContent(type="text", text=json.dumps(result.output, default=str))]

    return server


def rejected_path(output: Path) -> Path:
    """Where the stdio server writes the latest rejection's reason, beside ``output``."""
    return output.with_name(output.name + ".rejected")


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=True)


def server_from_args(argv: Sequence[str] | None = None) -> Server:
    """The server :func:`main` runs, built from its command-line arguments."""
    parser = argparse.ArgumentParser(prog="python -m literate.runtime.mcp_server")
    parser.add_argument("--project", required=True, help="the project folder")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--by", required=True, help="the agent id the tool calls are recorded by")
    parser.add_argument("--schema", required=True, help="a JSON file with the output schema")
    parser.add_argument("--output", required=True, help="where the submitted output is written")
    parser.add_argument("--rules", help="a JSON file with output rules checked after the schema")
    parser.add_argument(
        "--withheld", help="a JSON file with the ids of papers whose text is not given"
    )
    args = parser.parse_args(argv)
    withheld = json.loads(Path(args.withheld).read_text(encoding="utf-8")) if args.withheld else ()
    project = Path(args.project)
    store = ProjectStore.open(project.parent, project.name)
    tools = StageTools(
        default_registry(),
        ToolContext(
            store=store,
            checkpoint=args.checkpoint,
            protocol_version=store.meta.protocol_version,
            by=args.by,
            withheld=frozenset(withheld),
        ),
    )
    schema = json.loads(Path(args.schema).read_text(encoding="utf-8"))
    target = Path(args.output)

    def write(output: dict[str, Any]) -> None:
        target.write_text(json.dumps(output), encoding="utf-8")

    def reject(problem: str) -> None:
        rejected_path(target).write_text(problem, encoding="utf-8")

    rules = json.loads(Path(args.rules).read_text(encoding="utf-8")) if args.rules else None
    return stage_server(tools, schema, write, reject, rules)


def main(argv: Sequence[str] | None = None) -> int:
    """Serve one checkpoint's tools over stdio until the client disconnects."""
    server = server_from_args(argv)

    async def serve() -> None:
        async with stdio_server() as (read, write_stream):
            await server.run(read, write_stream, server.create_initialization_options())

    anyio.run(serve)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
