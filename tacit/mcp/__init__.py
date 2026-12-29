"""Model Context Protocol (MCP) server for Tacit's local dark knowledge graph."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__all__ = [
    "MCP_PROTOCOL_VERSION",
    "READ_ONLY_TOOL_DEFINITIONS",
    "TOOL_DEFINITIONS",
    "WRITE_TOOL_DEFINITIONS",
    "build_mcp_config_snippets",
    "create_mcp_server",
    "dispatch_tool",
    "reset_write_counter",
    "run_stdio_server",
]

if TYPE_CHECKING:
    from tacit.mcp.server import (
        MCP_PROTOCOL_VERSION,
        READ_ONLY_TOOL_DEFINITIONS,
        TOOL_DEFINITIONS,
        WRITE_TOOL_DEFINITIONS,
        build_mcp_config_snippets,
        create_mcp_server,
        dispatch_tool,
        reset_write_counter,
        run_stdio_server,
    )


def __getattr__(name: str) -> Any:
    if name in __all__:
        from tacit.mcp import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
