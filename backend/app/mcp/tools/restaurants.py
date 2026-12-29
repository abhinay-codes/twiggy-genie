"""MCP read tool for restaurant discovery (`search_restaurants`)."""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server import MCPServer
from pydantic import Field

from app.mcp.tools.common import READ_ONLY_TOOL_ANNOTATIONS, run_with_tool_session
from app.schemas.restaurant import RestaurantListResponse
from app.services import restaurant_service

RestaurantSortBy = Literal["rating", "name", "price_band"]
SortOrder = Literal["asc", "desc"]


def register_restaurant_tools(server: MCPServer) -> None:
    """Register read-only restaurant catalog tools on the given MCP server."""

    @server.tool(
        name="search_restaurants",
        title="Search Restaurants",
        description=(
            "Search active Twiggy Genie restaurants using optional filters for city, "
            "cuisine, open status, minimum rating, price band, and free-text query "
            "(substring match on restaurant name or cuisine). Supports deterministic "
            "sorting and pagination. Closed but active restaurants remain discoverable "
            "when `is_open` is omitted. Requires an authenticated MCP session."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
        structured_output=True,
    )
    async def search_restaurants(
        city: Annotated[
            str | None,
            Field(default=None, description="Optional city filter (case-insensitive, trimmed)."),
        ] = None,
        cuisine: Annotated[
            str | None,
            Field(default=None, description="Optional cuisine filter (case-insensitive, trimmed)."),
        ] = None,
        is_open: Annotated[
            bool | None,
            Field(
                default=None,
                description="Filter by open status; omit to include closed active restaurants.",
            ),
        ] = None,
        min_rating: Annotated[
            float | None,
            Field(default=None, ge=0.0, le=5.0, description="Minimum rating from 0.0 to 5.0."),
        ] = None,
        price_band: Annotated[
            int | None,
            Field(default=None, ge=1, le=4, description="Price band from 1 (budget) to 4 (fine dining)."),
        ] = None,
        q: Annotated[
            str | None,
            Field(
                default=None,
                description="Optional substring search matched against restaurant name or cuisine.",
            ),
        ] = None,
        sort_by: Annotated[
            RestaurantSortBy,
            Field(default="rating", description="Sort field: 'rating', 'name', or 'price_band'."),
        ] = "rating",
        sort_order: Annotated[
            SortOrder,
            Field(default="desc", description="Sort direction: 'asc' or 'desc'."),
        ] = "desc",
        limit: Annotated[
            int,
            Field(default=20, ge=1, le=100, description="Maximum results to return (1 to 100)."),
        ] = 20,
        offset: Annotated[
            int,
            Field(default=0, ge=0, description="Pagination offset (>= 0)."),
        ] = 0,
    ) -> RestaurantListResponse:
        return await run_with_tool_session(
            lambda session, _ctx: restaurant_service.list_restaurants(
                session,
                city=city,
                cuisine=cuisine,
                is_open=is_open,
                min_rating=min_rating,
                price_band=price_band,
                q=q,
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                offset=offset,
            ),
            tool_name="search_restaurants",
        )
