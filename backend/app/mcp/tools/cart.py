"""MCP cart tools (`view_cart`, `add_to_cart`)."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from app.mcp.tools.common import READ_ONLY_TOOL_ANNOTATIONS, run_with_tool_session
from app.schemas.cart import CartResponse
from app.services import cart_service

ADD_TO_CART_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)


def register_cart_tools(server: MCPServer) -> None:
    """Register read and write cart tools on the given MCP server."""

    @server.tool(
        name="view_cart",
        title="View Cart",
        description=(
            "Retrieve the authenticated user's current active shopping cart, including "
            "live dish prices, item quantities, subtotal (INR), cart version, and "
            "non-blocking budget status (`exceeds_budget`, `budget_remaining`). "
            "Returns a valid empty cart response when no items are present. Caller "
            "identity is derived exclusively from the verified bearer token."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
        structured_output=True,
    )
    async def view_cart() -> CartResponse:
        return await run_with_tool_session(
            lambda session, ctx: cart_service.get_cart(session, ctx.user_id),
            tool_name="view_cart",
        )

    @server.tool(
        name="add_to_cart",
        title="Add Dish to Cart",
        description=(
            "Add an available dish to the authenticated user's active shopping cart "
            "(increments quantity if the dish is already in the cart, up to 100). "
            "Enforces active/open restaurant, dish availability, single-restaurant cart "
            "rule, user dietary preference, allergen exclusions, and optional optimistic "
            "version checking (`expected_version`). Returns the updated cart with live "
            "prices and non-blocking budget status. Caller identity is derived exclusively "
            "from the verified bearer token."
        ),
        annotations=ADD_TO_CART_ANNOTATIONS,
        structured_output=True,
    )
    async def add_to_cart(
        dish_id: Annotated[
            str,
            Field(
                min_length=1,
                max_length=16,
                description="ID of an available dish belonging to an active, open restaurant (e.g., 'D0001').",
            ),
        ],
        quantity: Annotated[
            int,
            Field(
                ge=1,
                le=100,
                description="Positive integer quantity to add (1 to 100; total per dish capped at 100).",
            ),
        ],
        expected_version: Annotated[
            int | None,
            Field(
                default=None,
                ge=1,
                description="Optional optimistic concurrency check against the current cart version.",
            ),
        ] = None,
    ) -> CartResponse:
        return await run_with_tool_session(
            lambda session, ctx: cart_service.add_item(
                session,
                ctx.user_id,
                dish_id=dish_id,
                quantity=quantity,
                expected_version=expected_version,
            ),
            tool_name="add_to_cart",
        )
