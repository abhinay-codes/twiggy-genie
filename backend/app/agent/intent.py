"""Structured intent schema for Twiggy Genie conversational workflows (Phases 6.4–6.5)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

AgentIntentType = Literal[
    "discover_restaurants",
    "browse_menu",
    "dish_info",
    "add_to_cart",
    "update_quantity",
    "remove_item",
    "view_cart",
    "checkout",
    "confirm_order",
    "reject_confirmation",
    "track_order",
    "cancel_order",
    "clarify",
    "general",
]

# Backwards-compatible alias for Phase 6.4 imports.
DiscoveryIntentType = AgentIntentType

DietFilter = Literal["veg", "jain", "eggetarian", "nonveg"]
SpicePreference = Literal["mild", "medium", "spicy", "less_spicy"]


class CartItemIntent(BaseModel):
    """One dish entry extracted for single- or multi-dish `add_to_cart` requests."""

    model_config = ConfigDict(extra="forbid")

    dish_id: str | None = Field(default=None, max_length=16)
    dish_query: str | None = Field(default=None, max_length=120)
    item_index: int | None = Field(default=None, ge=1, le=100)
    quantity: int = Field(default=1, ge=1, le=100)

    @field_validator("dish_id", "dish_query")
    @classmethod
    def strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class ExtractedIntent(BaseModel):
    """Strict structured intent extracted from a user's message.

    Uses `extra='forbid'` so the model cannot inject privileged fields such as
    `user_id`, `user_confirmed`, `bearer_token`, or `confirmation_token`.
    """

    model_config = ConfigDict(extra="forbid")

    intent: AgentIntentType
    city: str | None = Field(default=None, max_length=80)
    cuisine: str | None = Field(default=None, max_length=80)
    diet_preference: DietFilter | None = None
    allergens: list[str] = Field(default_factory=list, max_length=20)
    spice_preference: SpicePreference | None = None
    max_budget: float | None = Field(default=None, gt=0, le=1_000_000.0)
    max_eta_minutes: int | None = Field(default=None, ge=1, le=240)
    restaurant_query: str | None = Field(default=None, max_length=120)
    restaurant_id: str | None = Field(default=None, max_length=16)
    restaurant_index: int | None = Field(default=None, ge=1, le=20)
    refers_to_last_restaurant: bool = False
    dish_query: str | None = Field(default=None, max_length=120)
    dish_id: str | None = Field(default=None, max_length=16)
    item_index: int | None = Field(default=None, ge=1, le=100)
    refers_to_last_dish: bool = False
    quantity: int | None = Field(default=None, ge=1, le=100)
    target_quantity: int | None = Field(default=None, ge=1, le=100)
    items: list[CartItemIntent] = Field(default_factory=list, max_length=10)
    delivery_address: str | None = Field(default=None, max_length=500)
    order_id: str | None = Field(default=None, max_length=64)
    cancel_reason: str | None = Field(default=None, max_length=500)
    refers_to_previous_restaurant: bool = False
    refers_to_previous_menu: bool = False
    needs_clarification: bool = False
    clarification_question: str | None = Field(default=None, max_length=300)

    @field_validator(
        "city",
        "cuisine",
        "restaurant_query",
        "restaurant_id",
        "dish_query",
        "dish_id",
        "delivery_address",
        "order_id",
        "cancel_reason",
        "clarification_question",
    )
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("allergens")
    @classmethod
    def normalize_allergens(cls, values: list[str]) -> list[str]:
        normalized: set[str] = set()
        for item in values:
            cleaned = item.strip().lower()
            if cleaned:
                normalized.add(cleaned)
        return sorted(normalized)
