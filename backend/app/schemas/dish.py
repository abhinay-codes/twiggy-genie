"""Pydantic v2 response schemas for menu and dish read endpoints."""

from typing import Literal

from pydantic import BaseModel, Field

VegType = Literal["veg", "egg", "nonveg"]


class DishItem(BaseModel):
    """Dish representation returned in restaurant menus."""

    id: str
    restaurant_id: str
    name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(..., ge=0, le=5)
    allergens: list[str] = Field(
        default_factory=list,
        description="Canonical sorted allergen codes present in this dish.",
    )
    price: float = Field(..., gt=0, description="Unit price in INR.")
    prep_minutes: int = Field(..., gt=0)
    rating: float = Field(..., ge=0.0, le=5.0)


class DishDetail(DishItem):
    """Detailed dish representation including parent restaurant summary fields."""

    restaurant_name: str
    restaurant_city: str
    restaurant_is_open: bool


class MenuListResponse(BaseModel):
    """Paginated response envelope for `GET /api/restaurants/{restaurant_id}/menu`."""

    restaurant_id: str
    items: list[DishItem]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1, le=100)
    offset: int = Field(..., ge=0)
