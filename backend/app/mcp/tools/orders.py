"""MCP checkout and order tools (`track_order`, `preview_order`, `place_order`, `cancel_order`)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from app.mcp.tools.common import READ_ONLY_TOOL_ANNOTATIONS, run_with_tool_session
from app.schemas.order import (
    CheckoutPreviewResponse,
    OrderResponse,
    OrderTrackingResponse,
)
from app.services import order_service

PREVIEW_ORDER_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)

PLACE_ORDER_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)

CANCEL_ORDER_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=False,
)


def _normalize_optional_non_blank(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank.")
    return cleaned


def _normalize_optional_reason(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def register_order_tools(server: MCPServer) -> None:
    """Register read and write checkout/order tools on the given MCP server."""

    @server.tool(
        name="track_order",
        title="Track Order",
        description=(
            "Retrieve current status, ETA, cancellation eligibility (`can_cancel`), "
            "lifecycle timestamps, and step-by-step timeline for an order owned by "
            "the authenticated user. Caller identity is derived exclusively from the "
            "verified bearer token; cross-user or missing orders return ORDER_NOT_FOUND."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
        structured_output=True,
    )
    async def track_order(
        order_id: Annotated[
            UUID,
            Field(description="UUID of the order owned by the authenticated user."),
        ],
    ) -> OrderTrackingResponse:
        return await run_with_tool_session(
            lambda session, ctx: order_service.track_order(session, ctx.user_id, order_id),
            tool_name="track_order",
        )

    @server.tool(
        name="preview_order",
        title="Preview Order",
        description=(
            "Create a 10-minute expiring checkout preview from the authenticated user's "
            "active cart. Revalidates restaurant active/open status, dish availability, "
            "dietary preference, and allergen exclusions; computes live Decimal totals "
            "(subtotal, delivery fee, tax, total), ETA, non-blocking budget status, and "
            "whether high-value confirmation (> 2000.00 INR) is required. Returns a "
            "single-use `confirmation_token` (and `high_value_confirmation_token` when "
            "total_amount strictly exceeds 2000.00 INR). Caller identity is derived "
            "exclusively from the verified bearer token."
        ),
        annotations=PREVIEW_ORDER_ANNOTATIONS,
        structured_output=True,
    )
    async def preview_order(
        delivery_address: Annotated[
            str | None,
            Field(
                default=None,
                max_length=500,
                description="Optional one-time delivery address override (does not mutate user profile).",
            ),
        ] = None,
    ) -> CheckoutPreviewResponse:
        def _run(session, ctx) -> CheckoutPreviewResponse:
            override = _normalize_optional_non_blank(
                delivery_address, field_name="delivery_address"
            )
            return order_service.create_preview(
                session,
                ctx.user_id,
                delivery_address_override=override,
            )

        return await run_with_tool_session(_run, tool_name="preview_order")

    @server.tool(
        name="place_order",
        title="Place Order",
        description=(
            "Atomically claim a valid, unexpired checkout preview, revalidate cart "
            "contents, live prices (rejecting PRICE_DRIFT), restaurant/dish availability, "
            "diet, and allergens, and place an order. Orders strictly above 2000.00 INR "
            "require the preview-bound HMAC `high_value_confirmation_token` (exact "
            "2000.00 INR does not). Obtaining a separate explicit user confirmation turn "
            "before passing `high_value_confirmation_token` is the caller/agent's "
            "responsibility. Failed validation rolls back the preview claim without "
            "consuming it. Caller identity is derived exclusively from the verified "
            "bearer token."
        ),
        annotations=PLACE_ORDER_ANNOTATIONS,
        structured_output=True,
    )
    async def place_order(
        preview_id: Annotated[
            UUID,
            Field(description="UUID of the checkout preview returned by `preview_order`."),
        ],
        confirmation_token: Annotated[
            str,
            Field(
                min_length=1,
                max_length=256,
                description="Single-use confirmation token returned by `preview_order`.",
            ),
        ],
        high_value_confirmation_token: Annotated[
            str | None,
            Field(
                default=None,
                max_length=256,
                description=(
                    "Preview-bound HMAC token required when total_amount strictly exceeds "
                    "2000.00 INR. Must only be passed after explicit user confirmation."
                ),
            ),
        ] = None,
    ) -> OrderResponse:
        def _run(session, ctx) -> OrderResponse:
            cleaned_token = _normalize_optional_non_blank(
                confirmation_token, field_name="confirmation_token"
            )
            assert cleaned_token is not None
            cleaned_hv = _normalize_optional_non_blank(
                high_value_confirmation_token,
                field_name="high_value_confirmation_token",
            )
            return order_service.place_order(
                session,
                ctx.user_id,
                preview_id=preview_id,
                confirmation_token=cleaned_token,
                high_value_confirmation_token=cleaned_hv,
            )

        return await run_with_tool_session(_run, tool_name="place_order")

    @server.tool(
        name="cancel_order",
        title="Cancel Order",
        description=(
            "Cancel an order owned by the authenticated user while it is in `confirmed` "
            "status. Repeated cancellation of an already-cancelled order is idempotent "
            "and returns the existing cancelled state unchanged. Orders in `preparing`, "
            "`out_for_delivery`, or `delivered` status cannot be cancelled and return "
            "INVALID_ORDER_TRANSITION. Caller identity is derived exclusively from the "
            "verified bearer token; cross-user or missing orders return ORDER_NOT_FOUND."
        ),
        annotations=CANCEL_ORDER_ANNOTATIONS,
        structured_output=True,
    )
    async def cancel_order(
        order_id: Annotated[
            UUID,
            Field(description="UUID of the order owned by the authenticated user."),
        ],
        reason: Annotated[
            str | None,
            Field(
                default=None,
                max_length=500,
                description="Optional cancellation reason (blank strings normalized to null).",
            ),
        ] = None,
    ) -> OrderResponse:
        def _run(session, ctx) -> OrderResponse:
            cleaned_reason = _normalize_optional_reason(reason)
            return order_service.cancel_order(
                session,
                ctx.user_id,
                order_id,
                reason=cleaned_reason,
            )

        return await run_with_tool_session(_run, tool_name="cancel_order")
