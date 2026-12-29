"""Shared checkout and order service layer (HTTP-agnostic).

Key guarantees:
- Reuses `cart_service.compute_cart_totals` and `cart_service.validate_diet_and_allergens`.
- Authoritative server-side pricing using `Decimal` (`ROUND_HALF_UP`).
- `order_previews` stores SHA-256 `token_hash` (plaintext token returned once) and
  canonical `cart_hash` covering cart contents, live prices, dietary/allergen metadata,
  address snapshot, fees, taxes, and totals.
- `total_amount > 2000.00` requires an explicit preview-bound HMAC confirmation token
  (exact `2000.00` does NOT trigger the guardrail; client booleans are rejected).
- Order placement executes inside ONE atomic transaction with lock ordering
  (`order_previews` -> `carts` -> read `restaurants`/`dishes`). Any failure, including
  missing/invalid high-value confirmation or price drift, rolls back the preview claim.
- Order cancellation is permitted strictly while `status == 'confirmed'` and is
  idempotent for already-cancelled orders.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import Settings, get_settings
from app.core.constants import HIGH_VALUE_THRESHOLD
from app.core.exceptions import DomainError
from app.core.security import generate_opaque_token, hash_token, verify_token_hash
from app.core.utils import quantize_money, to_utc
from app.schemas.auth import AuthenticatedUser
from app.models.cart import CartItem
from app.models.catalog import Dish, Restaurant
from app.models.order import Order, OrderItem
from app.repositories import cart_repository, order_repository
from app.schemas.order import (
    CheckoutPreviewResponse,
    OrderItemSnapshotResponse,
    OrderListResponse,
    OrderResponse,
    OrderSimulationResponse,
    OrderTimelineStep,
    OrderTrackingResponse,
)
from app.services.cart_service import (
    compute_budget_status,
    compute_cart_totals,
    validate_diet_and_allergens,
)
from app.services.profile_service import ProfileNotFoundError

_EARTH_RADIUS_KM = 6371.0

_NORMAL_FLOW: list[tuple[str, str]] = [
    ("confirmed", "Order Confirmed"),
    ("preparing", "Preparing"),
    ("out_for_delivery", "Out for Delivery"),
    ("delivered", "Delivered"),
]

ORDER_NEXT_STATUS: dict[str, str] = {
    "confirmed": "preparing",
    "preparing": "out_for_delivery",
    "out_for_delivery": "delivered",
}

ORDER_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "confirmed": frozenset({"preparing", "cancelled"}),
    "preparing": frozenset({"out_for_delivery"}),
    "out_for_delivery": frozenset({"delivered"}),
    "delivered": frozenset(),
    "cancelled": frozenset(),
}

_LIFECYCLE_TIMESTAMP_ATTR: dict[str, str] = {
    "preparing": "preparing_at",
    "out_for_delivery": "out_for_delivery_at",
    "delivered": "delivered_at",
}


class PreviewNotFoundError(DomainError, LookupError):
    """Raised when a preview does not exist for the authenticated user or token mismatches."""

    default_code = "PREVIEW_NOT_FOUND"


class OrderNotFoundError(DomainError, LookupError):
    """Raised when an order does not exist or belongs to another user."""

    default_code = "ORDER_NOT_FOUND"


class OrderConflictError(DomainError, ValueError):
    """Raised for empty carts, stale/expired/reused previews, closed restaurants, or invalid cancel."""

    default_code = "ORDER_CONFLICT"


class InvalidOrderTransitionError(OrderConflictError):
    """Raised when a requested or attempted order status transition violates the state machine."""

    default_code = "INVALID_ORDER_TRANSITION"


class HighValueConfirmationRequiredError(OrderConflictError):
    """Raised when `total_amount > 2000.00` without a valid second confirmation token."""

    default_code = "HIGH_VALUE_CONFIRMATION_REQUIRED"


class SimulatorDisabledError(DomainError, PermissionError):
    """Raised when the evaluation order simulator is invoked while disabled."""

    default_code = "SIMULATOR_DISABLED"


class SimulatorAccessDeniedError(DomainError, PermissionError):
    """Raised when a non-evaluation caller attempts to invoke the order simulator."""

    default_code = "SIMULATOR_ACCESS_DENIED"


def validate_order_transition(current_status: str, target_status: str) -> None:
    """Validate that `current_status -> target_status` is allowed by the order state machine."""
    allowed = ORDER_ALLOWED_TRANSITIONS.get(current_status)
    if allowed is None:
        raise InvalidOrderTransitionError(
            f"Unknown current order status: {current_status!r}."
        )
    if target_status not in allowed:
        raise InvalidOrderTransitionError(
            f"Invalid order status transition: '{current_status}' -> '{target_status}'.",
            details={
                "current_status": current_status,
                "target_status": target_status,
            },
        )


def _chronological_timestamp(order: Order, candidate: datetime) -> datetime:
    """Return a UTC timestamp >= every existing lifecycle timestamp on `order`."""
    existing = [
        to_utc(order.created_at),
        to_utc(order.preparing_at),
        to_utc(order.out_for_delivery_at),
        to_utc(order.delivered_at),
        to_utc(order.cancelled_at),
        to_utc(order.updated_at),
    ]
    floor = max(ts for ts in existing if ts is not None)
    return max(to_utc(candidate), floor)


def _compute_hv_digest(
    *,
    key: bytes,
    confirmation_token: str,
    preview_id: UUID,
    total_amount: Decimal,
    server_secret_mode: bool,
) -> str:
    amount_str = f"{quantize_money(total_amount):.2f}"
    if server_secret_mode:
        msg = f"hv-confirm:{preview_id}:{amount_str}:{hash_token(confirmation_token)}".encode(
            "utf-8"
        )
    else:
        msg = f"hv-confirm:{preview_id}:{amount_str}".encode("utf-8")
    return f"hv_{hmac.new(key, msg, hashlib.sha256).hexdigest()}"


def _resolve_hv_hmac_keys(
    *,
    confirmation_token: str,
    settings: Settings | None = None,
) -> tuple[list[tuple[bytes, bool]], bool]:
    """Return `(candidate_keys_with_mode, is_server_secret_mode)`.

    GAP-007 security contract:
    - When `HIGH_VALUE_HMAC_SECRET` is configured, signs and verifies strictly
      using server-side secret(s) (current + optional `previous` for rotation).
    - In `staging`/`production`, fails closed (`RuntimeError`) if
      `HIGH_VALUE_HMAC_SECRET` is absent — never derives HMAC from `confirmation_token`.
    - In `development`/`testing` when unset, preserves legacy preview-token derivation
      for backward compatibility with existing local/test workflows.
    """
    cfg = settings if settings is not None else get_settings()
    primary = (
        cfg.high_value_hmac_secret.get_secret_value().strip()
        if cfg.high_value_hmac_secret is not None
        else ""
    )
    previous = (
        cfg.high_value_hmac_previous_secret.get_secret_value().strip()
        if cfg.high_value_hmac_previous_secret is not None
        else ""
    )
    if primary:
        keys: list[tuple[bytes, bool]] = [(primary.encode("utf-8"), True)]
        if previous:
            keys.append((previous.encode("utf-8"), True))
        return keys, True
    if cfg.app_env in ("staging", "production"):
        raise RuntimeError(
            "HIGH_VALUE_HMAC_SECRET must be configured in staging and production environments."
        )
    return [(confirmation_token.encode("utf-8"), False)], False


def compute_high_value_token(
    *,
    confirmation_token: str,
    preview_id: UUID,
    total_amount: Decimal,
    settings: Settings | None = None,
) -> str:
    """Derive a preview-, amount-, and token-bound high-value confirmation token via HMAC-SHA256."""
    keys, server_mode = _resolve_hv_hmac_keys(
        confirmation_token=confirmation_token, settings=settings
    )
    key_bytes, _mode = keys[0]
    return _compute_hv_digest(
        key=key_bytes,
        confirmation_token=confirmation_token,
        preview_id=preview_id,
        total_amount=total_amount,
        server_secret_mode=server_mode,
    )


def verify_high_value_token(
    *,
    confirmation_token: str,
    preview_id: UUID,
    total_amount: Decimal,
    candidate: str,
    settings: Settings | None = None,
) -> bool:
    """Constant-time verification supporting zero-downtime `HIGH_VALUE_HMAC_SECRET` rotation."""
    cleaned = candidate.strip()
    if not cleaned:
        return False
    keys, _server_mode = _resolve_hv_hmac_keys(
        confirmation_token=confirmation_token, settings=settings
    )
    matched = False
    for key_bytes, mode in keys:
        expected = _compute_hv_digest(
            key=key_bytes,
            confirmation_token=confirmation_token,
            preview_id=preview_id,
            total_amount=total_amount,
            server_secret_mode=mode,
        )
        if hmac.compare_digest(cleaned, expected):
            matched = True
    return matched


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return _EARTH_RADIUS_KM * c


def calculate_eta(
    *,
    items: list[tuple[CartItem, Dish, list[str]]],
    restaurant: Restaurant,
    delivery_lat: Decimal | None,
    delivery_lng: Decimal | None,
    settings: Settings,
) -> tuple[int, str]:
    """Calculate `max(prep_minutes) + travel_minutes` (parallel prep interpretation)."""
    prep_minutes = max(dish.prep_minutes for _item, dish, _allergens in items)
    if delivery_lat is not None and delivery_lng is not None:
        dist_km = _haversine_km(
            float(restaurant.lat),
            float(restaurant.lng),
            float(delivery_lat),
            float(delivery_lng),
        )
        road_km = dist_km * settings.eta_road_factor
        travel_minutes = (
            math.ceil((road_km / settings.eta_avg_speed_kmh) * 60.0)
            + settings.eta_handoff_minutes
        )
        eta_source = "haversine"
    else:
        travel_minutes = settings.eta_default_travel_minutes
        eta_source = "default_travel_time"
    return max(1, prep_minutes + travel_minutes), eta_source


def _calculate_fees(
    subtotal: Decimal,
    settings: Settings,
) -> tuple[Decimal, Decimal, Decimal]:
    """Compute `(delivery_fee, tax_amount, total_amount)` from settings using `Decimal`."""
    delivery_fee = quantize_money(Decimal(settings.delivery_fee_inr))
    tax_rate = Decimal(settings.tax_rate)
    tax_amount = quantize_money(subtotal * tax_rate)
    total_amount = quantize_money(subtotal + delivery_fee + tax_amount)
    return delivery_fee, tax_amount, total_amount


def _build_snapshot_and_hash(
    *,
    cart_id: UUID,
    user_id: UUID,
    restaurant_id: str,
    delivery_address: str | None,
    items: list[tuple[CartItem, Dish, list[str]]],
    settings: Settings,
) -> tuple[list[dict[str, Any]], Decimal, Decimal, Decimal, Decimal, str]:
    """Build deterministic `items_snapshot`, totals, and SHA-256 `cart_hash`."""
    computed, subtotal = compute_cart_totals(items)
    delivery_fee, tax_amount, total_amount = _calculate_fees(subtotal, settings)

    # Sort deterministically by dish_id so cart_hash is invariant to query order.
    sorted_computed = sorted(computed, key=lambda entry: entry[1].id)
    snapshot: list[dict[str, Any]] = []
    canonical_items: list[dict[str, Any]] = []
    for item, dish, allergens, unit_price, line_total in sorted_computed:
        sorted_allergens = sorted(set(allergens))
        entry = {
            "dish_id": dish.id,
            "dish_name": dish.name,
            "quantity": item.quantity,
            "unit_price": f"{unit_price:.2f}",
            "line_total": f"{line_total:.2f}",
            "veg_type": dish.veg_type,
            "jain_friendly": dish.jain_friendly,
            "allergens": sorted_allergens,
        }
        snapshot.append(entry)
        canonical_items.append(entry)

    payload = {
        "cart_id": str(cart_id),
        "user_id": str(user_id),
        "restaurant_id": restaurant_id,
        "delivery_address": delivery_address,
        "items": canonical_items,
        "subtotal": f"{subtotal:.2f}",
        "delivery_fee": f"{delivery_fee:.2f}",
        "tax_amount": f"{tax_amount:.2f}",
        "total_amount": f"{total_amount:.2f}",
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    cart_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return snapshot, subtotal, delivery_fee, tax_amount, total_amount, cart_hash


def _validate_checkout_items(
    *,
    restaurant: Restaurant | None,
    items: list[tuple[CartItem, Dish, list[str]]],
    diet: str,
    user_allergens: set[str],
) -> None:
    if restaurant is None or not items:
        raise OrderConflictError(
            "Cart is empty. Add items before checking out.",
            code="EMPTY_CART",
        )
    if not restaurant.is_active:
        raise OrderConflictError(
            "Restaurant is no longer active.",
            code="ORDER_RESTAURANT_UNAVAILABLE",
            details={"restaurant_id": restaurant.id, "reason": "inactive"},
        )
    if not restaurant.is_open:
        raise OrderConflictError(
            "Restaurant is currently closed and not accepting orders.",
            code="ORDER_RESTAURANT_UNAVAILABLE",
            details={"restaurant_id": restaurant.id, "reason": "closed"},
        )
    for _item, dish, dish_allergens in items:
        if not dish.is_available:
            raise OrderConflictError(
                f"Dish '{dish.name}' ({dish.id}) is no longer available.",
                code="ORDER_DISH_UNAVAILABLE",
                details={"dish_id": dish.id, "restaurant_id": restaurant.id},
            )
        validate_diet_and_allergens(
            diet=diet,
            user_allergens=user_allergens,
            dish=dish,
            dish_allergens=dish_allergens,
        )


def _snapshot_to_response(entry: dict[str, Any]) -> OrderItemSnapshotResponse:
    return OrderItemSnapshotResponse(
        dish_id=entry["dish_id"],
        dish_name=entry["dish_name"],
        quantity=int(entry["quantity"]),
        unit_price=float(Decimal(str(entry["unit_price"]))),
        line_total=float(Decimal(str(entry["line_total"]))),
        veg_type=entry["veg_type"],
        jain_friendly=bool(entry["jain_friendly"]),
        allergens=list(entry.get("allergens", [])),
    )


def _order_to_response(
    order: Order,
    restaurant_name: str,
    items: list[OrderItem],
) -> OrderResponse:
    return OrderResponse(
        id=order.id,
        preview_id=order.preview_id,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant_name,
        status=order.status,  # type: ignore[arg-type]
        items=[
            OrderItemSnapshotResponse(
                dish_id=item.dish_id,
                dish_name=item.dish_name_snapshot,
                quantity=item.quantity,
                unit_price=float(item.unit_price_snapshot),
                line_total=float(item.line_total_snapshot),
                veg_type=item.veg_type_snapshot,
                jain_friendly=item.jain_friendly_snapshot,
                allergens=list(item.allergens_snapshot),
            )
            for item in items
        ],
        subtotal=float(order.subtotal),
        delivery_fee=float(order.delivery_fee),
        tax_amount=float(order.tax_amount),
        total_amount=float(order.total_amount),
        currency="INR",
        delivery_address=order.delivery_address_snapshot,
        eta_minutes=order.eta_minutes_snapshot,
        high_value_confirmed=order.high_value_confirmed,
        high_value_confirmed_at=to_utc(order.high_value_confirmed_at),
        preparing_at=to_utc(order.preparing_at),
        out_for_delivery_at=to_utc(order.out_for_delivery_at),
        delivered_at=to_utc(order.delivered_at),
        cancelled_at=to_utc(order.cancelled_at),
        cancellation_reason=order.cancellation_reason,
        created_at=to_utc(order.created_at),
        updated_at=to_utc(order.updated_at),
    )


def _build_timeline(order: Order) -> list[OrderTimelineStep]:
    if order.status == "cancelled":
        return [
            OrderTimelineStep(
                status="confirmed",
                label="Order Confirmed",
                reached=True,
                current=False,
                timestamp=to_utc(order.created_at),
            ),
            OrderTimelineStep(
                status="cancelled",
                label="Cancelled",
                reached=True,
                current=True,
                timestamp=to_utc(order.cancelled_at),
            ),
        ]

    status_keys = [key for key, _label in _NORMAL_FLOW]
    current_idx = status_keys.index(order.status)
    step_timestamps: dict[str, datetime | None] = {
        "confirmed": to_utc(order.created_at),
        "preparing": to_utc(order.preparing_at),
        "out_for_delivery": to_utc(order.out_for_delivery_at),
        "delivered": to_utc(order.delivered_at),
    }
    timeline: list[OrderTimelineStep] = []
    for idx, (key, label) in enumerate(_NORMAL_FLOW):
        reached = idx <= current_idx
        current = idx == current_idx
        timeline.append(
            OrderTimelineStep(
                status=key,  # type: ignore[arg-type]
                label=label,
                reached=reached,
                current=current,
                timestamp=step_timestamps.get(key),
            )
        )
    return timeline


def create_preview(
    session: Session,
    user_id: UUID,
    *,
    delivery_address_override: str | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> CheckoutPreviewResponse:
    """Create a 10-minute expiring checkout preview from the user's active cart."""
    cfg = settings or get_settings()
    now_ts = now.astimezone(UTC) if now is not None else datetime.now(UTC)

    try:
        profile_data = order_repository.get_user_profile_for_checkout(session, user_id)
        if profile_data is None:
            raise ProfileNotFoundError("User profile not found.")
        profile, user_allergens = profile_data

        view = cart_repository.get_active_cart_view(session, user_id)
        if view is None:
            raise OrderConflictError(
                "Cart is empty. Add items before checking out.",
                code="EMPTY_CART",
            )
        cart, restaurant, items = view

        _validate_checkout_items(
            restaurant=restaurant,
            items=items,
            diet=profile.diet,
            user_allergens=user_allergens,
        )
        assert restaurant is not None  # guarded by _validate_checkout_items

        delivery_address = (
            delivery_address_override
            if delivery_address_override is not None
            else profile.delivery_address
        )
        eta_minutes, eta_source = calculate_eta(
            items=items,
            restaurant=restaurant,
            delivery_lat=profile.delivery_lat,
            delivery_lng=profile.delivery_lng,
            settings=cfg,
        )

        (
            snapshot,
            subtotal,
            delivery_fee,
            tax_amount,
            total_amount,
            cart_hash,
        ) = _build_snapshot_and_hash(
            cart_id=cart.id,
            user_id=user_id,
            restaurant_id=restaurant.id,
            delivery_address=delivery_address,
            items=items,
            settings=cfg,
        )

        requires_high_value = total_amount > HIGH_VALUE_THRESHOLD
        exceeds_budget, budget_remaining = compute_budget_status(
            budget=profile.budget, amount=total_amount
        )
        confirmation_token = generate_opaque_token()
        token_hash = hash_token(confirmation_token)
        expires_at = now_ts + timedelta(seconds=cfg.preview_ttl_seconds)

        preview = order_repository.create_order_preview(
            session,
            token_hash=token_hash,
            user_id=user_id,
            cart_id=cart.id,
            restaurant_id=restaurant.id,
            cart_version=cart.version,
            cart_hash=cart_hash,
            items_snapshot=snapshot,
            subtotal=subtotal,
            delivery_fee=delivery_fee,
            tax_amount=tax_amount,
            total_amount=total_amount,
            eta_minutes=eta_minutes,
            delivery_address_snapshot=delivery_address,
            requires_high_value_confirm=requires_high_value,
            created_at=now_ts,
            expires_at=expires_at,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    hv_token: str | None = None
    hv_message: str | None = None
    if requires_high_value:
        hv_token = compute_high_value_token(
            confirmation_token=confirmation_token,
            preview_id=preview.id,
            total_amount=total_amount,
        )
        hv_message = (
            f"Order total ({total_amount:.2f} INR) exceeds 2000.00 INR. "
            "Supply high_value_confirmation_token to explicitly confirm placement."
        )

    return CheckoutPreviewResponse(
        preview_id=preview.id,
        confirmation_token=confirmation_token,
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=[_snapshot_to_response(entry) for entry in snapshot],
        subtotal=float(subtotal),
        delivery_fee=float(delivery_fee),
        tax_amount=float(tax_amount),
        total_amount=float(total_amount),
        exceeds_budget=exceeds_budget,
        budget_remaining=float(budget_remaining) if budget_remaining is not None else None,
        currency="INR",
        eta_minutes=eta_minutes,
        eta_source=eta_source,  # type: ignore[arg-type]
        delivery_address=delivery_address,
        requires_high_value_confirm=requires_high_value,
        high_value_confirmation_token=hv_token,
        confirmation_message=hv_message,
        expires_at=to_utc(preview.expires_at),
        created_at=to_utc(preview.created_at),
    )


def place_order(
    session: Session,
    user_id: UUID,
    *,
    preview_id: UUID,
    confirmation_token: str,
    high_value_confirmation_token: str | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> OrderResponse:
    """Atomically claim a preview, revalidate cart/prices/safety, and place an order."""
    cfg = settings or get_settings()
    now_ts = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    token_hash = hash_token(confirmation_token)

    try:
        # Step 1-2: Atomically claim preview (`order_previews` lock acquired first).
        claimed = order_repository.claim_preview_atomically(
            session,
            preview_id=preview_id,
            token_hash=token_hash,
            user_id=user_id,
            now_ts=now_ts,
        )
        if claimed is None:
            existing = order_repository.get_preview_by_id_and_user(
                session, preview_id, user_id
            )
            if existing is None or not verify_token_hash(
                confirmation_token, existing.token_hash
            ):
                raise PreviewNotFoundError("Preview not found.")
            if existing.consumed_at is not None:
                raise OrderConflictError(
                    "Checkout preview has already been used.",
                    code="PREVIEW_ALREADY_USED",
                    details={"preview_id": str(preview_id)},
                )
            if existing.expires_at <= now_ts:
                raise OrderConflictError(
                    "Checkout preview has expired. Please create a new preview.",
                    code="PREVIEW_EXPIRED",
                    details={"preview_id": str(preview_id)},
                )
            raise OrderConflictError(
                "Checkout preview cannot be used.",
                code="ORDER_CONFLICT",
                details={"preview_id": str(preview_id)},
            )

        # Step 3: Lock the referenced cart (`carts` lock acquired second).
        cart = order_repository.get_cart_by_id_for_update(session, claimed.cart_id)
        if cart is None or cart.user_id != user_id:
            raise OrderConflictError("Associated cart is no longer available.")
        if cart.status != "active":
            raise OrderConflictError("Cart has already been checked out or is inactive.")
        if cart.restaurant_id != claimed.restaurant_id:
            raise OrderConflictError(
                "Cart restaurant has changed since preview. Please create a new preview."
            )

        # Step 4-6: Revalidate current items using the already locked cart.id.
        profile_data = order_repository.get_user_profile_for_checkout(session, user_id)
        if profile_data is None:
            raise ProfileNotFoundError("User profile not found.")
        profile, user_allergens = profile_data

        restaurant, items = cart_repository.get_cart_items_with_dishes(session, cart.id)
        if not items:
            raise OrderConflictError(
                "Cart is empty. Please create a new preview.",
                code="EMPTY_CART",
            )

        _validate_checkout_items(
            restaurant=restaurant,
            items=items,
            diet=profile.diet,
            user_allergens=user_allergens,
        )
        assert restaurant is not None

        (
            snapshot,
            subtotal,
            delivery_fee,
            tax_amount,
            total_amount,
            current_cart_hash,
        ) = _build_snapshot_and_hash(
            cart_id=cart.id,
            user_id=user_id,
            restaurant_id=restaurant.id,
            delivery_address=claimed.delivery_address_snapshot,
            items=items,
            settings=cfg,
        )

        if (
            cart.version != claimed.cart_version
            or current_cart_hash != claimed.cart_hash
            or total_amount != claimed.total_amount
            or subtotal != claimed.subtotal
        ):
            raise OrderConflictError(
                "Cart contents or menu prices have changed since preview. "
                "Please request a new checkout preview.",
                code="PRICE_DRIFT",
                details={
                    "preview_id": str(claimed.id),
                    "preview_cart_version": claimed.cart_version,
                    "current_cart_version": cart.version,
                    "preview_total": f"{claimed.total_amount:.2f}",
                    "current_total": f"{total_amount:.2f}",
                },
            )

        # Step 7: Validate high-value confirmation (`> 2000.00` only; exact 2000.00 passes).
        is_high_value = claimed.total_amount > HIGH_VALUE_THRESHOLD
        if is_high_value:
            if not high_value_confirmation_token or not verify_high_value_token(
                confirmation_token=confirmation_token,
                preview_id=claimed.id,
                total_amount=claimed.total_amount,
                candidate=high_value_confirmation_token,
            ):
                raise HighValueConfirmationRequiredError(
                    "Orders above 2000.00 INR require a valid high_value_confirmation_token.",
                    details={
                        "preview_id": str(claimed.id),
                        "threshold": f"{HIGH_VALUE_THRESHOLD:.2f}",
                        "total_amount": f"{claimed.total_amount:.2f}",
                    },
                )

        # Step 8: Create immutable Order row.
        order_ts = max(now_ts, claimed.created_at)
        order = order_repository.create_order(
            session,
            user_id=user_id,
            restaurant_id=claimed.restaurant_id,
            source_cart_id=cart.id,
            preview_id=claimed.id,
            subtotal=subtotal,
            delivery_fee=delivery_fee,
            tax_amount=tax_amount,
            total_amount=total_amount,
            delivery_address_snapshot=claimed.delivery_address_snapshot,
            eta_minutes_snapshot=claimed.eta_minutes,
            high_value_confirmed=is_high_value,
            high_value_confirmed_at=order_ts if is_high_value else None,
            created_at=order_ts,
        )

        # Step 9: Create immutable OrderItem snapshot rows.
        order_items = [
            OrderItem(
                dish_id=entry["dish_id"],
                quantity=int(entry["quantity"]),
                dish_name_snapshot=entry["dish_name"],
                unit_price_snapshot=Decimal(entry["unit_price"]),
                line_total_snapshot=Decimal(entry["line_total"]),
                veg_type_snapshot=entry["veg_type"],
                jain_friendly_snapshot=bool(entry["jain_friendly"]),
                allergens_snapshot=list(entry["allergens"]),
            )
            for entry in snapshot
        ]
        order_repository.create_order_items(
            session,
            order_id=order.id,
            items=order_items,
        )

        # Step 10: Clear active cart items and mark cart checked_out.
        # Keep cart.restaurant_id intact to satisfy fk_order_previews_cart_user_rest.
        cart_repository.delete_all_cart_items(session, cart.id)
        cart.status = "checked_out"
        cart.version += 1
        cart.updated_at = max(order_ts, cart.created_at)
        session.flush()

        # Step 11: Commit atomically.
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise OrderConflictError(
            "Order placement conflicted with an existing order or concurrent checkout."
        ) from exc
    except Exception:
        session.rollback()
        raise

    return _order_to_response(order, restaurant.name, order_items)


def list_orders(
    session: Session,
    user_id: UUID,
    *,
    limit: int = 20,
    offset: int = 0,
) -> OrderListResponse:
    """List paginated orders owned strictly by `user_id`."""
    if not (1 <= limit <= 100):
        raise ValueError("limit must be between 1 and 100.")
    if offset < 0:
        raise ValueError("offset must be >= 0.")

    rows, total = order_repository.list_orders_by_user(
        session, user_id, limit=limit, offset=offset
    )
    return OrderListResponse(
        items=[_order_to_response(order, rest_name, items) for order, rest_name, items in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def get_order(
    session: Session,
    user_id: UUID,
    order_id: UUID,
) -> OrderResponse:
    """Return full order details scoped strictly to `user_id`."""
    row = order_repository.get_order_detail_by_id_and_user(session, order_id, user_id)
    if row is None:
        raise OrderNotFoundError("Order not found.")
    order, restaurant_name, items = row
    return _order_to_response(order, restaurant_name, items)


def get_order_by_preview(
    session: Session,
    user_id: UUID,
    preview_id: UUID,
) -> OrderResponse | None:
    """Read-only reconciliation lookup returning the order placed from `preview_id`, if any.

    Strictly scoped to `user_id` so cross-user preview probes never leak order data.
    """
    row = order_repository.get_order_detail_by_preview_and_user(
        session, preview_id, user_id
    )
    if row is None:
        return None
    order, restaurant_name, items = row
    return _order_to_response(order, restaurant_name, items)


def track_order(
    session: Session,
    user_id: UUID,
    order_id: UUID,
) -> OrderTrackingResponse:
    """Return order tracking status and lifecycle timeline scoped strictly to `user_id`."""
    row = order_repository.get_order_by_id_and_user(session, order_id, user_id)
    if row is None:
        raise OrderNotFoundError("Order not found.")
    order, restaurant_name = row
    return OrderTrackingResponse(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant_name,
        status=order.status,  # type: ignore[arg-type]
        eta_minutes=order.eta_minutes_snapshot,
        delivery_address=order.delivery_address_snapshot,
        can_cancel=(order.status == "confirmed"),
        preparing_at=to_utc(order.preparing_at),
        out_for_delivery_at=to_utc(order.out_for_delivery_at),
        delivered_at=to_utc(order.delivered_at),
        created_at=to_utc(order.created_at),
        updated_at=to_utc(order.updated_at),
        cancelled_at=to_utc(order.cancelled_at),
        cancellation_reason=order.cancellation_reason,
        timeline=_build_timeline(order),
    )


def cancel_order(
    session: Session,
    user_id: UUID,
    order_id: UUID,
    *,
    reason: str | None = None,
    now: datetime | None = None,
) -> OrderResponse:
    """Cancel an order only while `status == 'confirmed'` (idempotent if already cancelled)."""
    now_ts = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    try:
        row = order_repository.get_order_by_id_and_user(
            session, order_id, user_id, for_update=True
        )
        if row is None:
            raise OrderNotFoundError("Order not found.")
        order, restaurant_name = row

        if order.status == "cancelled":
            # Explicit idempotent behavior: return current cancelled state unchanged.
            items = order_repository.load_order_items(session, order.id)
            return _order_to_response(order, restaurant_name, items)

        if order.status != "confirmed":
            raise InvalidOrderTransitionError(
                f"Order cannot be cancelled while in '{order.status}' status."
            )

        validate_order_transition(order.status, "cancelled")
        cancel_ts = _chronological_timestamp(order, now_ts)
        order.status = "cancelled"
        if order.cancelled_at is None:
            order.cancelled_at = cancel_ts
        order.cancellation_reason = reason
        order.updated_at = cancel_ts
        flag_modified(order, "updated_at")
        session.flush()
        items = order_repository.load_order_items(session, order.id)
        session.commit()
    except Exception:
        session.rollback()
        raise

    return _order_to_response(order, restaurant_name, items)


def _advance_order_status_with_previous(
    session: Session,
    order_id: UUID,
    *,
    user_id: UUID | None = None,
    now: datetime | None = None,
) -> tuple[str, OrderResponse]:
    """Internal helper returning `(previous_status_under_lock, updated_order)`."""
    now_ts = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    try:
        if user_id is not None:
            row = order_repository.get_order_by_id_and_user(
                session, order_id, user_id, for_update=True
            )
        else:
            row = order_repository.get_order_by_id(session, order_id, for_update=True)

        if row is None:
            raise OrderNotFoundError("Order not found.")
        order, restaurant_name = row
        previous_status = order.status

        next_status = ORDER_NEXT_STATUS.get(previous_status)
        if next_status is None:
            raise InvalidOrderTransitionError(
                f"Order in terminal status '{previous_status}' cannot be advanced."
            )
        validate_order_transition(previous_status, next_status)

        step_ts = _chronological_timestamp(order, now_ts)
        order.status = next_status
        ts_attr = _LIFECYCLE_TIMESTAMP_ATTR[next_status]
        if getattr(order, ts_attr) is None:
            setattr(order, ts_attr, step_ts)
        order.updated_at = step_ts
        flag_modified(order, "updated_at")
        session.flush()
        items = order_repository.load_order_items(session, order.id)
        session.commit()
    except Exception:
        session.rollback()
        raise

    return previous_status, _order_to_response(order, restaurant_name, items)


def internal_advance_order_status(
    session: Session,
    order_id: UUID,
    *,
    now: datetime | None = None,
) -> OrderResponse:
    """INTERNAL/FULFILLMENT ONLY: advance any order by one valid state-machine step.

    Does NOT enforce user ownership or eval-only simulator guards. Never expose
    this function directly to customers, REST routes, MCP tools, or agent nodes.
    """
    _prev, updated = _advance_order_status_with_previous(
        session, order_id, user_id=None, now=now
    )
    return updated


def advance_order_status(
    session: Session,
    order_id: UUID,
    *,
    user_id: UUID,
    now: datetime | None = None,
) -> OrderResponse:
    """User-facing: advance an owned order by exactly one valid forward step.

    Requires explicit non-null keyword-only `user_id` so external callers cannot
    accidentally advance another user's order.
    """
    if not isinstance(user_id, UUID):
        raise OrderNotFoundError(
            "Order not found.",
            details={"reason": "missing_caller_identity"},
        )
    _prev, updated = _advance_order_status_with_previous(
        session, order_id, user_id=user_id, now=now
    )
    return updated


def simulate_next_order_status(
    session: Session,
    order_id: UUID,
    *,
    actor: AuthenticatedUser,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> OrderSimulationResponse:
    """Evaluation-only deterministic simulator advancing caller's order by one step.

    Enforces ALL security guards inside the service layer (not just REST routers):
    1. `settings.enable_order_simulator` must be `True` (`SIMULATOR_DISABLED`).
    2. `actor` must be a valid `AuthenticatedUser` with `is_eval_user == True`
       AND `role == 'eval_user'` (`SIMULATOR_ACCESS_DENIED`).
    3. Strictly scoped to `actor.user_id` (missing or cross-user order -> `OrderNotFoundError`).
    """
    cfg = settings or get_settings()
    if not cfg.enable_order_simulator:
        raise SimulatorDisabledError("Order simulator is disabled.")
    if (
        not isinstance(actor, AuthenticatedUser)
        or not actor.is_eval_user
        or actor.role != "eval_user"
    ):
        raise SimulatorAccessDeniedError(
            "Order simulator is restricted to evaluation users."
        )

    user_id = actor.user_id
    try:
        previous_status, updated = _advance_order_status_with_previous(
            session, order_id, user_id=user_id, now=now
        )
        return OrderSimulationResponse(
            order_id=updated.id,
            previous_status=previous_status,  # type: ignore[arg-type]
            status=updated.status,
            advanced=True,
            message=f"Order advanced from '{previous_status}' to '{updated.status}'.",
            order=updated,
        )
    except InvalidOrderTransitionError:
        current_row = order_repository.get_order_detail_by_id_and_user(
            session, order_id, user_id
        )
        if current_row is None:
            raise OrderNotFoundError("Order not found.")
        order, restaurant_name, items = current_row
        current_order = _order_to_response(order, restaurant_name, items)
        return OrderSimulationResponse(
            order_id=current_order.id,
            previous_status=current_order.status,
            status=current_order.status,
            advanced=False,
            message=f"Order is in terminal status '{current_order.status}' and did not advance.",
            order=current_order,
        )
