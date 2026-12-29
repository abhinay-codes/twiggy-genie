"""Authenticated checkout preview and order REST API endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, require_scopes
from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import EVAL_ONLY_SCOPES
from app.schemas.auth import AuthenticatedUser
from app.schemas.order import (
    CheckoutPreviewRequest,
    CheckoutPreviewResponse,
    OrderCancelRequest,
    OrderListResponse,
    OrderPlaceRequest,
    OrderResponse,
    OrderSimulateRequest,
    OrderSimulationResponse,
    OrderTrackingResponse,
)
from app.services import order_service
from app.services.cart_service import DietaryRestrictionError
from app.services.order_service import (
    OrderConflictError,
    OrderNotFoundError,
    PreviewNotFoundError,
    SimulatorAccessDeniedError,
    SimulatorDisabledError,
)
from app.services.profile_service import ProfileNotFoundError

checkout_router = APIRouter(prefix="/api/checkout", tags=["checkout"])
router = APIRouter(prefix="/api/orders", tags=["orders"])


@checkout_router.post(
    "/preview",
    response_model=CheckoutPreviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_checkout_preview(
    payload: CheckoutPreviewRequest | None = None,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CheckoutPreviewResponse:
    """Create a 10-minute expiring checkout preview from the authenticated user's cart."""
    try:
        return order_service.create_preview(
            db,
            current_user.user_id,
            delivery_address_override=(
                payload.delivery_address if payload is not None else None
            ),
        )
    except ProfileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except (DietaryRestrictionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def place_order(
    payload: OrderPlaceRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Atomically validate preview, confirm high-value guardrail, and place an order."""
    try:
        return order_service.place_order(
            db,
            current_user.user_id,
            preview_id=payload.preview_id,
            confirmation_token=payload.confirmation_token,
            high_value_confirmation_token=payload.high_value_confirmation_token,
        )
    except (PreviewNotFoundError, ProfileNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except (DietaryRestrictionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("", response_model=OrderListResponse)
def list_orders(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderListResponse:
    """List paginated orders belonging to the authenticated user."""
    try:
        return order_service.list_orders(
            db,
            current_user.user_id,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Retrieve a single order belonging to the authenticated user."""
    try:
        return order_service.get_order(db, current_user.user_id, order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from exc


@router.get("/{order_id}/track", response_model=OrderTrackingResponse)
def track_order(
    order_id: UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderTrackingResponse:
    """Retrieve status and lifecycle timeline for an authenticated user's order."""
    try:
        return order_service.track_order(db, current_user.user_id, order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from exc


@router.post("/{order_id}/cancel", response_model=OrderResponse)
def cancel_order(
    order_id: UUID,
    payload: OrderCancelRequest | None = None,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Cancel an order only while in `confirmed` status (idempotent if already cancelled)."""
    try:
        return order_service.cancel_order(
            db,
            current_user.user_id,
            order_id,
            reason=payload.reason if payload is not None else None,
        )
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from exc
    except OrderConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.post("/{order_id}/simulate-next", response_model=OrderSimulationResponse)
def simulate_next_order_status(
    order_id: UUID,
    _payload: OrderSimulateRequest | None = None,
    current_user: AuthenticatedUser = Depends(require_scopes(EVAL_ONLY_SCOPES)),
    db: Session = Depends(get_db),
) -> OrderSimulationResponse:
    """Guarded eval-only endpoint advancing an order by one deterministic lifecycle step.

    Disabled by default (`ENABLE_ORDER_SIMULATOR=false`). Requires both
    `current_user.is_eval_user == True` and `current_user.role == 'eval_user'`.
    Never accepts an arbitrary target status from the request body.
    """
    settings = get_settings()
    try:
        return order_service.simulate_next_order_status(
            db,
            order_id,
            actor=current_user,
            settings=settings,
        )
    except (SimulatorDisabledError, SimulatorAccessDeniedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from exc
