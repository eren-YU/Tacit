"""Read-only Model Context Protocol (MCP) server for Tacit's local dark knowledge graph."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__all__ = [
    "MCP_PROTOCOL_VERSION",
    "TOOL_DEFINITIONS",
    "build_mcp_config_snippets",
    "handle_rpc_message",
    "run_stdio_server",
]

if TYPE_CHECKING:
    from tacit.mcp.server import (
        MCP_PROTOCOL_VERSION,
        TOOL_DEFINITIONS,
        build_mcp_config_snippets,
        handle_rpc_message,
        run_stdio_server,
    )


def __getattr__(name: str) -> Any:
    if name in __all__:
        from tacit.mcp import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
