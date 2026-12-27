"""Pydantic v2 request and response schemas for authenticated cart APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CartItemAddRequest(BaseModel):
    """Request body for `POST /api/cart/items` (client prices strictly forbidden)."""

    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(..., min_length=1, max_length=16)
    quantity: int = Field(..., ge=1, le=100)
    expected_version: int | None = Field(
        default=None,
        ge=1,
        description="Optional optimistic concurrency check against carts.version.",
    )

    @field_validator("dish_id")
    @classmethod
    def check_dish_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("dish_id must not be blank.")
        return cleaned


class CartItemUpdateRequest(BaseModel):
    """Request body for `PUT /api/cart/items/{item_id}` (client prices strictly forbidden)."""

    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(..., ge=1, le=100)
    expected_version: int | None = Field(
        default=None,
        ge=1,
        description="Optional optimistic concurrency check against carts.version.",
    )


class CartItemResponse(BaseModel):
    """Single line item computed from live `dishes.price` using Decimal arithmetic."""

    id: UUID
    dish_id: str
    dish_name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str] = Field(default_factory=list)
    quantity: int = Field(..., ge=1, le=100)
    unit_price: float = Field(..., gt=0)
    line_total: float = Field(..., gt=0)


class CartResponse(BaseModel):
    """Active cart representation for the authenticated user."""

    id: UUID | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    restaurant_is_open: bool | None = None
    status: Literal["active"] = "active"
    version: int = Field(..., ge=0)
    items: list[CartItemResponse] = Field(default_factory=list)
    subtotal: float = Field(..., ge=0)
    exceeds_budget: bool = False
    budget_remaining: float | None = Field(
        default=None,
        description="Stored profile budget minus cart subtotal (negative when exceeded); null if unlimited.",
    )
    currency: Literal["INR"] = "INR"
    updated_at: datetime | None = None
