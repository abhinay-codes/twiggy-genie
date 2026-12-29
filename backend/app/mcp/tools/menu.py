"""MCP read tool for restaurant menu discovery (`get_menu`)."""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server import MCPServer
from pydantic import Field

from app.mcp.tools.common import READ_ONLY_TOOL_ANNOTATIONS, run_with_tool_session
from app.schemas.dish import MenuListResponse
from app.services import dish_service

VegTypeFilter = Literal["veg", "egg", "nonveg"]
MenuSortBy = Literal["rating", "price", "prep_minutes", "spice_level", "name"]
SortOrder = Literal["asc", "desc"]


def register_menu_tools(server: MCPServer) -> None:
    """Register read-only menu tools on the given MCP server."""

    @server.tool(
        name="get_menu",
        title="Get Restaurant Menu",
        description=(
            "Retrieve available dishes for an active restaurant with optional filters "
            "for veg_type ('veg', 'egg', 'nonveg'), jain_friendly, spice level (0–5), "
            "allergen exclusions (canonical codes validated against the allergens table), "
            "price range (INR), and dish name search. Note: jain_friendly does NOT imply "
            "allergen-free; specify `exclude_allergen` explicitly when needed. Supports "
            "deterministic sorting and pagination. Requires an authenticated MCP session."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
        structured_output=True,
    )
    async def get_menu(
        restaurant_id: Annotated[
            str,
            Field(min_length=1, max_length=16, description="Active restaurant ID (e.g., 'R001')."),
        ],
        veg_type: Annotated[
            VegTypeFilter | None,
            Field(default=None, description="Optional diet category filter: 'veg', 'egg', or 'nonveg'."),
        ] = None,
        jain_friendly: Annotated[
            bool | None,
            Field(
                default=None,
                description="If true, return only Jain-friendly dishes (does NOT imply allergen-free).",
            ),
        ] = None,
        min_spice: Annotated[
            int | None,
            Field(default=None, ge=0, le=5, description="Minimum spice level (0 to 5)."),
        ] = None,
        max_spice: Annotated[
            int | None,
            Field(default=None, ge=0, le=5, description="Maximum spice level (0 to 5)."),
        ] = None,
        exclude_allergen: Annotated[
            list[str] | None,
            Field(
                default=None,
                description=(
                    "Canonical allergen codes to exclude (e.g., ['peanut', 'dairy']). "
                    "Unknown codes are rejected with UNKNOWN_ALLERGEN."
                ),
            ),
        ] = None,
        min_price: Annotated[
            float | None,
            Field(default=None, gt=0, description="Minimum dish price in INR (> 0)."),
        ] = None,
        max_price: Annotated[
            float | None,
            Field(default=None, gt=0, description="Maximum dish price in INR (> 0)."),
        ] = None,
        q: Annotated[
            str | None,
            Field(default=None, description="Optional substring search matched against dish name."),
        ] = None,
        sort_by: Annotated[
            MenuSortBy,
            Field(
                default="rating",
                description="Sort field: 'rating', 'price', 'prep_minutes', 'spice_level', or 'name'.",
            ),
        ] = "rating",
        sort_order: Annotated[
            SortOrder,
            Field(default="desc", description="Sort direction: 'asc' or 'desc'."),
        ] = "desc",
        limit: Annotated[
            int,
            Field(default=20, ge=1, le=100, description="Maximum dishes to return (1 to 100)."),
        ] = 20,
        offset: Annotated[
            int,
            Field(default=0, ge=0, description="Pagination offset (>= 0)."),
        ] = 0,
    ) -> MenuListResponse:
        return await run_with_tool_session(
            lambda session, _ctx: dish_service.get_restaurant_menu(
                session,
                restaurant_id,
                veg_type=veg_type,
                jain_friendly=jain_friendly,
                min_spice=min_spice,
                max_spice=max_spice,
                exclude_allergen=exclude_allergen,
                min_price=min_price,
                max_price=max_price,
                q=q,
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                offset=offset,
            ),
            tool_name="get_menu",
        )
