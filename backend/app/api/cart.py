"""Authenticated shopping cart REST API endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.database import get_db
from app.schemas.auth import AuthenticatedUser
from app.schemas.cart import CartItemAddRequest, CartItemUpdateRequest, CartResponse
from app.services import cart_service
from app.services.cart_service import (
    CartConflictError,
    CartItemNotFoundError,
    DietaryRestrictionError,
)
from app.services.dish_service import DishNotFoundError
from app.services.profile_service import ProfileNotFoundError

router = APIRouter(prefix="/api/cart", tags=["cart"])


@router.get("", response_model=CartResponse)
def get_cart(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Retrieve the authenticated user's active cart without creating a record on read."""
    return cart_service.get_cart(db, current_user.user_id)


@router.post("/items", response_model=CartResponse)
def add_cart_item(
    payload: CartItemAddRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Add a dish to the authenticated user's active cart (increments if already present)."""
    try:
        return cart_service.add_item(
            db,
            current_user.user_id,
            dish_id=payload.dish_id,
            quantity=payload.quantity,
            expected_version=payload.expected_version,
        )
    except (DishNotFoundError, ProfileNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except CartConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except (DietaryRestrictionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.put("/items/{item_id}", response_model=CartResponse)
def update_cart_item(
    item_id: UUID,
    payload: CartItemUpdateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Update quantity for an item in the authenticated user's active cart."""
    try:
        return cart_service.update_item_quantity(
            db,
            current_user.user_id,
            item_id,
            quantity=payload.quantity,
            expected_version=payload.expected_version,
        )
    except (CartItemNotFoundError, DishNotFoundError, ProfileNotFoundError) as exc:
        detail = (
            "Cart item not found."
            if isinstance(exc, CartItemNotFoundError)
            else str(exc)
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=detail,
        ) from exc
    except CartConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except (DietaryRestrictionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.delete("/items/{item_id}", response_model=CartResponse)
def remove_cart_item(
    item_id: UUID,
    expected_version: int | None = Query(default=None, ge=1),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Remove an item from the authenticated user's active cart."""
    try:
        return cart_service.remove_item(
            db,
            current_user.user_id,
            item_id,
            expected_version=expected_version,
        )
    except CartItemNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cart item not found.",
        ) from exc
    except CartConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.delete("", response_model=CartResponse)
def clear_cart(
    expected_version: int | None = Query(default=None, ge=1),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Clear all items from the authenticated user's active cart while keeping it active."""
    try:
        return cart_service.clear_cart(
            db,
            current_user.user_id,
            expected_version=expected_version,
        )
    except CartConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
