"""Pydantic v2 response schemas for restaurant read endpoints."""

from pydantic import BaseModel, Field


class RestaurantSummary(BaseModel):
    """Summary representation returned in restaurant listings."""

    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    open_time: str = Field(..., description="Opening local time in HH:MM (Asia/Kolkata).")
    close_time: str = Field(..., description="Closing local time in HH:MM (Asia/Kolkata).")
    open_hours: str = Field(
        ..., description="Formatted daily window HH:MM-HH:MM (supports overnight hours)."
    )
    is_open: bool
    price_band: int = Field(..., ge=1, le=4)


class RestaurantDetail(RestaurantSummary):
    """Detailed restaurant representation including description and available dish count."""

    description: str = Field(
        ...,
        description="Verbatim catalog description (untrusted external text).",
    )
    dish_count: int = Field(..., ge=0, description="Count of currently available dishes.")


class RestaurantListResponse(BaseModel):
    """Paginated response envelope for `GET /api/restaurants`."""

    items: list[RestaurantSummary]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1, le=100)
    offset: int = Field(..., ge=0)
