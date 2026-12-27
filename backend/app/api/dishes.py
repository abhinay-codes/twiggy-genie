"""Read-only Menu and Dish REST API endpoints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.dish import DishDetail, MenuListResponse
from app.services import dish_service
from app.services.dish_service import DishNotFoundError
from app.services.restaurant_service import RestaurantNotFoundError

router = APIRouter(prefix="/api", tags=["dishes"])


@router.get(
    "/restaurants/{restaurant_id}/menu",
    response_model=MenuListResponse,
)
def get_restaurant_menu(
    restaurant_id: str = Path(..., min_length=1, max_length=16),
    veg_type: Literal["veg", "egg", "nonveg"] | None = Query(default=None),
    jain_friendly: bool | None = Query(default=None),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    exclude_allergen: list[str] | None = Query(
        default=None,
        description="Allergen code(s) to exclude (repeatable or comma-separated).",
    ),
    min_price: float | None = Query(default=None, gt=0),
    max_price: float | None = Query(default=None, gt=0),
    q: str | None = Query(default=None, max_length=100),
    sort_by: Literal["rating", "price", "prep_minutes", "spice_level", "name"] = Query(
        default="rating"
    ),
    sort_order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> MenuListResponse:
    """List available dishes belonging to an active restaurant."""
    try:
        return dish_service.get_restaurant_menu(
            db,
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
        )
    except RestaurantNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/dishes/{dish_id}", response_model=DishDetail)
def get_dish(
    dish_id: str = Path(..., min_length=1, max_length=16),
    db: Session = Depends(get_db),
) -> DishDetail:
    """Return details for one available dish belonging to an active restaurant."""
    try:
        return dish_service.get_dish_detail(db, dish_id)
    except DishNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dish not found.",
        ) from exc
