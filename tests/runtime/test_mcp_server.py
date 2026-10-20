"""The MCP server for a checkpoint's stage tools, through the SDK's in-memory session (H5-5a)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from literate.core.flow import ProjectFlow
from literate.runtime.base import MAX_CORRECTIONS
from literate.runtime.mcp_server import SUBMIT_TOOL, stage_server
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext
from tests.stages.test_filter import _to_filter

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["yes", "no"]}},
    "required": ["verdict"],
    "additionalProperties": False,
}


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "mcp", "MCP", "scoping")
    _to_filter(flow)
    return flow


def _tools(flow: ProjectFlow, checkpoint: str = "filter") -> StageTools:
    store = flow.store
    context = ToolContext(
        store=store,
        checkpoint=checkpoint,
        protocol_version=store.meta.protocol_version,
        by="filter-agent",
    )
    return StageTools(default_registry(), context)


def _session(flow: ProjectFlow, submitted: list[dict[str, Any]], checkpoint: str = "filter") -> Any:
    server = stage_server(_tools(flow, checkpoint), SCHEMA, submitted.append)
    return create_connected_server_and_client_session(server)


def test_lists_the_allowed_tools_and_submit(flow: ProjectFlow) -> None:
    async def run() -> list[str]:
        async with _session(flow, []) as client:
            listed = await client.list_tools()
            names = [t.name for t in listed.tools]
            submit = next(t for t in listed.tools if t.name == SUBMIT_TOOL)
            assert submit.inputSchema == SCHEMA
            return names

    names = anyio.run(run)
    in_process = [s.name for s in _tools(flow).specs()]
    assert names == [*in_process, SUBMIT_TOOL]
    assert "list_papers" in names and "search_database" not in names  # filter's allowlist
    assert "approve" not in names and "send_back" not in names


def test_a_call_runs_through_the_executor_and_is_audited(flow: ProjectFlow) -> None:
    async def run() -> Any:
        async with _session(flow, []) as client:
            return await client.call_tool("list_papers", {})

    result = anyio.run(run)
    assert not result.isError
    papers = json.loads(result.content[0].text)
    assert {p["id"] for p in papers["papers"]} == {"p-abs", "p-text"}
    (event,) = [e for e in flow.store.read("events") if e.kind == "tool.call"]
    assert event.by == "filter-agent" and event.data["ok"] is True


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("read_paper_pages", {"paper_id": "p-nope"}, "p-nope"),
        ("search_database", {"database": "openalex", "query": "x"}, "not available at checkpoint"),
        ("approve", {}, "not available at checkpoint"),
    ],
)
def test_refused_calls_are_error_results(
    flow: ProjectFlow, name: str, arguments: dict[str, Any], message: str
) -> None:
    async def run() -> Any:
        async with _session(flow, []) as client:
            return await client.call_tool(name, arguments)

    result = anyio.run(run)
    assert result.isError and message in result.content[0].text


def test_submit_validates_and_hands_over(flow: ProjectFlow) -> None:
    submitted: list[dict[str, Any]] = []

    async def run() -> tuple[Any, Any]:
        async with _session(flow, submitted) as client:
            bad = await client.call_tool(SUBMIT_TOOL, {"verdict": "maybe"})
            good = await client.call_tool(SUBMIT_TOOL, {"verdict": "yes"})
            return bad, good

    bad, good = anyio.run(run)
    assert bad.isError and "does not match the schema at verdict" in bad.content[0].text
    assert not good.isError and submitted == [{"verdict": "yes"}]


def test_the_first_submission_stands(flow: ProjectFlow) -> None:
    submitted: list[dict[str, Any]] = []

    async def run() -> Any:
        async with _session(flow, submitted) as client:
            await client.call_tool(SUBMIT_TOOL, {"verdict": "yes"})
            return await client.call_tool(SUBMIT_TOOL, {"verdict": "no"})

    second = anyio.run(run)
    assert second.isError and "already submitted" in second.content[0].text
    assert submitted == [{"verdict": "yes"}]


def test_the_entry_point_writes_the_submission(flow: ProjectFlow, tmp_path: Path) -> None:
    from literate.runtime.mcp_server import server_from_args

    schema, output = tmp_path / "schema.json", tmp_path / "out.json"
    schema.write_text(json.dumps(SCHEMA))
    server = server_from_args(
        [
            "--project",
            str(flow.store.path),
            "--checkpoint",
            "filter",
            "--by",
            "filter-agent",
            "--schema",
            str(schema),
            "--output",
            str(output),
        ]
    )

    async def run() -> None:
        async with create_connected_server_and_client_session(server) as client:
            await client.call_tool(SUBMIT_TOOL, {"verdict": "no"})

    anyio.run(run)
    assert json.loads(output.read_text()) == {"verdict": "no"}


def test_submissions_after_the_last_correction_are_refused(flow: ProjectFlow) -> None:
    submitted: list[dict[str, Any]] = []
    rejected: list[str] = []
    server = stage_server(_tools(flow), SCHEMA, submitted.append, rejected.append)

    async def run() -> list[Any]:
        async with create_connected_server_and_client_session(server) as client:
            bad = [
                await client.call_tool(SUBMIT_TOOL, {"verdict": "maybe"})
                for _ in range(MAX_CORRECTIONS + 1)
            ]
            return [*bad, await client.call_tool(SUBMIT_TOOL, {"verdict": "yes"})]

    results = anyio.run(run)
    assert all(r.isError and "rejected:" in r.content[0].text for r in results[:-1])
    last = results[-1]
    assert last.isError and "no more corrections" in last.content[0].text
    assert submitted == [] and len(rejected) == MAX_CORRECTIONS + 1
    assert "does not match the schema at verdict" in rejected[-1]


def test_the_entry_point_writes_the_last_rejection(flow: ProjectFlow, tmp_path: Path) -> None:
    from literate.runtime.mcp_server import rejected_path, server_from_args

    schema, output = tmp_path / "schema.json", tmp_path / "out.json"
    schema.write_text(json.dumps(SCHEMA))
    argv = ["--project", str(flow.store.path), "--checkpoint", "filter", "--by", "filter-agent"]
    server = server_from_args([*argv, "--schema", str(schema), "--output", str(output)])

    async def run() -> None:
        async with create_connected_server_and_client_session(server) as client:
            await client.call_tool(SUBMIT_TOOL, {"verdict": "maybe"})

    anyio.run(run)
    assert not output.exists()
    assert "does not match the schema at verdict" in rejected_path(output).read_text()


def test_output_rules_are_checked_but_not_listed(flow: ProjectFlow, tmp_path: Path) -> None:
    from literate.runtime.mcp_server import server_from_args

    rules = {"properties": {"verdict": {"const": "no"}}}
    schema, output, rules_file = tmp_path / "s.json", tmp_path / "o.json", tmp_path / "r.json"
    schema.write_text(json.dumps(SCHEMA))
    rules_file.write_text(json.dumps(rules))
    argv = ["--project", str(flow.store.path), "--checkpoint", "filter", "--by", "filter-agent"]
    server = server_from_args(
        [*argv, "--schema", str(schema), "--output", str(output), "--rules", str(rules_file)]
    )

    async def run() -> tuple[Any, Any, Any]:
        async with create_connected_server_and_client_session(server) as client:
            listed = await client.list_tools()
            bad = await client.call_tool(SUBMIT_TOOL, {"verdict": "yes"})
            good = await client.call_tool(SUBMIT_TOOL, {"verdict": "no"})
            return listed, bad, good

    listed, bad, good = anyio.run(run)
    submit = next(t for t in listed.tools if t.name == SUBMIT_TOOL)
    assert submit.inputSchema == SCHEMA
    assert bad.isError and "rejected:" in bad.content[0].text and not good.isError
    assert json.loads(output.read_text()) == {"verdict": "no"}
