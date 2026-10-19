"""Tool registry with per-checkpoint allowlists and the stage tools (SPEC §3.5)."""

from literate.tools.allowlists import ALLOWLISTS, allowed_tools
from literate.tools.read_tools import register_read_tools
from literate.tools.registry import (
    RESERVED_NAMES,
    RegistryError,
    StageTools,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
)
from literate.tools.search_tools import register_search_tools
from literate.tools.snowball_tools import register_snowball_tools


def default_registry() -> ToolRegistry:
    """Every tool implemented so far: the read tools, ``search_database`` and the lookups."""
    return register_snowball_tools(register_search_tools(register_read_tools(ToolRegistry())))


__all__ = [
    "ALLOWLISTS",
    "RESERVED_NAMES",
    "RegistryError",
    "StageTools",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "allowed_tools",
    "default_registry",
    "register_read_tools",
    "register_search_tools",
    "register_snowball_tools",
]
