"""Read-only Restaurant REST API endpoints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.restaurant import RestaurantDetail, RestaurantListResponse
from app.services import restaurant_service
from app.services.restaurant_service import RestaurantNotFoundError

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


@router.get("", response_model=RestaurantListResponse)
def list_restaurants(
    city: str | None = Query(default=None, max_length=80),
    cuisine: str | None = Query(default=None, max_length=80),
    is_open: bool | None = Query(default=None),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    price_band: int | None = Query(default=None, ge=1, le=4),
    q: str | None = Query(default=None, max_length=100),
    sort_by: Literal["rating", "name", "price_band"] = Query(default="rating"),
    sort_order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> RestaurantListResponse:
    """List active restaurants with optional filters, deterministic sorting, and pagination."""
    return restaurant_service.list_restaurants(
        db,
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
    )


@router.get("/{restaurant_id}", response_model=RestaurantDetail)
def get_restaurant(
    restaurant_id: str = Path(..., min_length=1, max_length=16),
    db: Session = Depends(get_db),
) -> RestaurantDetail:
    """Return details and available dish count for one active restaurant."""
    try:
        return restaurant_service.get_restaurant_detail(db, restaurant_id)
    except RestaurantNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        ) from exc
