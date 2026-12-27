"""Pydantic v2 request and response schemas for checkout previews and orders."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

OrderStatus = Literal[
    "confirmed",
    "preparing",
    "out_for_delivery",
    "delivered",
    "cancelled",
]


class CheckoutPreviewRequest(BaseModel):
    """Optional request body for `POST /api/checkout/preview` (never accepts totals/prices)."""

    model_config = ConfigDict(extra="forbid")

    delivery_address: str | None = Field(
        default=None,
        max_length=500,
        description="Optional one-time delivery address override (does not mutate user profile).",
    )

    @field_validator("delivery_address")
    @classmethod
    def check_delivery_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("delivery_address must not be blank.")
        return cleaned


class OrderItemSnapshotResponse(BaseModel):
    """Immutable dish snapshot stored in `order_previews.items_snapshot` and `order_items`."""

    dish_id: str | None = None
    dish_name: str
    quantity: int = Field(..., ge=1, le=100)
    unit_price: float = Field(..., gt=0)
    line_total: float = Field(..., gt=0)
    veg_type: str
    jain_friendly: bool
    allergens: list[str] = Field(default_factory=list)


class CheckoutPreviewResponse(BaseModel):
    """Server-issued expiring checkout preview returned by `POST /api/checkout/preview`."""

    preview_id: UUID
    confirmation_token: str
    cart_id: UUID
    cart_version: int = Field(..., ge=1)
    restaurant_id: str
    restaurant_name: str
    items: list[OrderItemSnapshotResponse]
    subtotal: float = Field(..., gt=0)
    delivery_fee: float = Field(..., ge=0)
    tax_amount: float = Field(..., ge=0)
    total_amount: float = Field(..., gt=0)
    exceeds_budget: bool = False
    budget_remaining: float | None = Field(
        default=None,
        description="Stored profile budget minus final order total (negative when exceeded); null if unlimited.",
    )
    currency: Literal["INR"] = "INR"
    eta_minutes: int = Field(..., gt=0)
    eta_source: Literal["haversine", "default_travel_time"]
    delivery_address: str | None = None
    requires_high_value_confirm: bool
    high_value_confirmation_token: str | None = None
    confirmation_message: str | None = None
    expires_at: datetime
    created_at: datetime


class OrderPlaceRequest(BaseModel):
    """Request body for `POST /api/orders`.

    Client-supplied totals, prices, user IDs, and boolean confirmation flags are
    strictly rejected via `extra='forbid'`.
    """

    model_config = ConfigDict(extra="forbid")

    preview_id: UUID
    confirmation_token: str = Field(..., min_length=1, max_length=256)
    high_value_confirmation_token: str | None = Field(
        default=None,
        max_length=256,
        description="Required when the preview total_amount strictly exceeds 2000 INR.",
    )

    @field_validator("confirmation_token")
    @classmethod
    def check_confirmation_token(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("confirmation_token must not be blank.")
        return cleaned

    @field_validator("high_value_confirmation_token")
    @classmethod
    def check_hv_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("high_value_confirmation_token must not be blank.")
        return cleaned


class OrderCancelRequest(BaseModel):
    """Optional body for `POST /api/orders/{order_id}/cancel`."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class OrderResponse(BaseModel):
    """Committed/historical order representation using immutable purchase-time snapshots."""

    id: UUID
    preview_id: UUID
    restaurant_id: str
    restaurant_name: str
    status: OrderStatus
    items: list[OrderItemSnapshotResponse]
    subtotal: float = Field(..., gt=0)
    delivery_fee: float = Field(..., ge=0)
    tax_amount: float = Field(..., ge=0)
    total_amount: float = Field(..., gt=0)
    currency: Literal["INR"] = "INR"
    delivery_address: str | None = None
    eta_minutes: int = Field(..., gt=0)
    high_value_confirmed: bool
    high_value_confirmed_at: datetime | None = None
    preparing_at: datetime | None = None
    out_for_delivery_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class OrderListResponse(BaseModel):
    """Paginated list of orders owned by the authenticated user."""

    items: list[OrderResponse]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1, le=100)
    offset: int = Field(..., ge=0)


class OrderTimelineStep(BaseModel):
    """Single lifecycle step exposed by `GET /api/orders/{order_id}/track`."""

    status: OrderStatus
    label: str
    reached: bool
    current: bool
    timestamp: datetime | None = None


class OrderTrackingResponse(BaseModel):
    """Tracking status and timeline for an order owned by the authenticated user."""

    order_id: UUID
    restaurant_id: str
    restaurant_name: str
    status: OrderStatus
    eta_minutes: int = Field(..., gt=0)
    delivery_address: str | None = None
    can_cancel: bool
    preparing_at: datetime | None = None
    out_for_delivery_at: datetime | None = None
    delivered_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    timeline: list[OrderTimelineStep]


class OrderSimulateRequest(BaseModel):
    """Empty body schema for `POST /api/orders/{order_id}/simulate-next`.

    Strictly rejects arbitrary target statuses or any unexpected fields.
    """

    model_config = ConfigDict(extra="forbid")


class OrderSimulationResponse(BaseModel):
    """Result of one deterministic order simulator step."""

    order_id: UUID
    previous_status: OrderStatus
    status: OrderStatus
    advanced: bool
    message: str
    order: OrderResponse
