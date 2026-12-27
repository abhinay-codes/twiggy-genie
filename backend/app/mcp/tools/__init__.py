"""Registration entrypoint for Twiggy Genie MCP tools."""

from __future__ import annotations

from mcp.server import MCPServer

from app.mcp.tools.cart import register_cart_tools
from app.mcp.tools.menu import register_menu_tools
from app.mcp.tools.orders import register_order_tools
from app.mcp.tools.restaurants import register_restaurant_tools

READ_TOOL_NAMES: tuple[str, ...] = (
    "search_restaurants",
    "get_menu",
    "view_cart",
    "track_order",
)

WRITE_TOOL_NAMES: tuple[str, ...] = (
    "add_to_cart",
    "preview_order",
    "place_order",
    "cancel_order",
)

ALL_TOOL_NAMES: tuple[str, ...] = READ_TOOL_NAMES + WRITE_TOOL_NAMES


def register_all_tools(server: MCPServer) -> None:
    """Register all eight Twiggy Genie MCP tools (4 read + 4 write) on `server`."""
    register_restaurant_tools(server)
    register_menu_tools(server)
    register_cart_tools(server)
    register_order_tools(server)


# Alias kept for Phase 5.2 callers; registers all tools registered by cart/order modules.
register_read_tools = register_all_tools

__all__ = [
    "ALL_TOOL_NAMES",
    "READ_TOOL_NAMES",
    "WRITE_TOOL_NAMES",
    "register_all_tools",
    "register_cart_tools",
    "register_menu_tools",
    "register_order_tools",
    "register_read_tools",
    "register_restaurant_tools",
]
