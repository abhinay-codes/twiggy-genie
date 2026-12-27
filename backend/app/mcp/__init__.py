"""Twiggy Genie Model Context Protocol (MCP) server package."""

from app.mcp.auth import MCPBearerAuthMiddleware, make_db_session_provider
from app.mcp.context import (
    MCPRequestContext,
    get_authenticated_user,
    get_current_mcp_context,
    get_mcp_context,
)
from app.mcp.server import (
    MCP_ENDPOINT_PATH,
    MCP_SERVER_NAME,
    MCP_SERVER_VERSION,
    MCPServerRuntime,
    create_mcp_runtime,
    create_mcp_server,
)

__all__ = [
    "MCPBearerAuthMiddleware",
    "MCPRequestContext",
    "MCPServerRuntime",
    "MCP_ENDPOINT_PATH",
    "MCP_SERVER_NAME",
    "MCP_SERVER_VERSION",
    "create_mcp_runtime",
    "create_mcp_server",
    "get_authenticated_user",
    "get_current_mcp_context",
    "get_mcp_context",
    "make_db_session_provider",
]
