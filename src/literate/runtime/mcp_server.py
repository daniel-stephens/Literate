"""An MCP server exposing one checkpoint's stage tools (SPEC §3.4, backlog H5-5).

:func:`stage_server` wraps a :class:`~literate.tools.registry.StageTools` executor: it lists the
checkpoint's allowed, registered tools plus ``submit_output`` (its parameters are the stage's output
schema) and runs every call through the executor, so the allowlist, the argument checks and the
``tool.call`` audit events are the same as for the in-process runtimes. A refused or failing call is
an MCP error result, never a crash. The first valid ``submit_output`` goes to ``on_submit``; later
ones are refused.

Run as ``python -m literate.runtime.mcp_server --project DIR --checkpoint C --by ID --schema FILE
--output FILE`` for an agent CLI that speaks MCP over stdio: the submitted output is written to
``--output`` as JSON, the one file this module writes (its parent process names it).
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
from literate.runtime.base import SUBMIT_TOOL, ToolCall, validate_output
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext

SUBMIT_DESCRIPTION = (
    "Submit the stage's final output. Its arguments are the output itself, following the schema."
)


def stage_server(
    tools: StageTools,
    output_schema: dict[str, Any] | None,
    on_submit: Callable[[dict[str, Any]], None],
) -> Server:
    """An MCP server offering ``tools`` and ``submit_output`` (see the module doc)."""
    server: Server = Server("literate")
    schema = output_schema or {"type": "object"}
    submitted: list[bool] = []  # the first valid submission stands

    @server.list_tools()  # type: ignore[misc, no-untyped-call]
    async def list_tools() -> list[types.Tool]:
        listed = [
            types.Tool(name=s.name, description=s.description, inputSchema=s.parameters)
            for s in tools.specs()
        ]
        listed.append(
            types.Tool(name=SUBMIT_TOOL, description=SUBMIT_DESCRIPTION, inputSchema=schema)
        )
        return listed

    @server.call_tool(validate_input=False)  # type: ignore[misc]  # executor and schema validate
    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        if name == SUBMIT_TOOL:
            if submitted:
                return _error("the output was already submitted; the first submission stands")
            problem = validate_output(arguments, schema)
            if problem is not None:
                return _error(problem)
            submitted.append(True)
            on_submit(arguments)
            return [types.TextContent(type="text", text="submitted")]
        call = ToolCall(id=f"mcp-{uuid.uuid4().hex[:12]}", name=name, arguments=arguments or {})
        result = await anyio.to_thread.run_sync(tools.call, call)  # a slow tool must not block
        if result.error is not None:
            return _error(result.error)
        return [types.TextContent(type="text", text=json.dumps(result.output, default=str))]

    return server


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
    args = parser.parse_args(argv)
    project = Path(args.project)
    store = ProjectStore.open(project.parent, project.name)
    tools = StageTools(
        default_registry(),
        ToolContext(
            store=store,
            checkpoint=args.checkpoint,
            protocol_version=store.meta.protocol_version,
            by=args.by,
        ),
    )
    schema = json.loads(Path(args.schema).read_text(encoding="utf-8"))
    target = Path(args.output)

    def write(output: dict[str, Any]) -> None:
        target.write_text(json.dumps(output), encoding="utf-8")

    return stage_server(tools, schema, write)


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
