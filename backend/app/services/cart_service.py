"""Shared shopping cart service layer (HTTP-agnostic, Option A live dish pricing).

Design notes:
- Uses live `dishes.price` via SQL JOINs (no price column on `cart_items`).
  Immutable price snapshots belong to `order_previews.items_snapshot` and
  `order_items.unit_price_snapshot` in Phase 3.6.
- All monetary calculations (`unit_price`, `line_total`, `subtotal`) use `Decimal`
  with `ROUND_HALF_UP` quantization to 2 decimal places.
- Duplicate `POST /api/cart/items` for the same `dish_id` increments quantity up to
  the maximum cap (`100`).
- Every mutation locks the active cart row with `SELECT ... FOR UPDATE`, optionally
  checks `expected_version`, bumps `carts.version`, and enforces the empty-cart
  invariant (`0` items => `restaurant_id = NULL`) inside one transaction.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.utils import quantize_money, to_utc
from app.models.cart import Cart, CartItem
from app.models.catalog import Dish, Restaurant
from app.repositories import cart_repository
from app.schemas.cart import CartItemResponse, CartResponse
from app.services.dish_service import DishNotFoundError
from app.services.profile_service import ProfileNotFoundError

MAX_ITEM_QUANTITY = 100


class CartItemNotFoundError(DomainError, LookupError):
    """Raised when a cart item does not exist in the authenticated user's active cart."""

    default_code = "CART_ITEM_NOT_FOUND"


class CartConflictError(DomainError, ValueError):
    """Raised for cross-restaurant adds, closed restaurants, stale versions, or qty overflow."""

    default_code = "CART_CONFLICT"


class DietaryRestrictionError(DomainError, ValueError):
    """Raised when a dish violates the user's diet or excluded allergen restrictions."""

    default_code = "DIET_VIOLATION"


def compute_cart_totals(
    items: list[tuple[CartItem, Dish, list[str]]],
) -> tuple[list[tuple[CartItem, Dish, list[str], Decimal, Decimal]], Decimal]:
    """Compute exact `Decimal` unit prices, line totals, and cart subtotal."""
    computed: list[tuple[CartItem, Dish, list[str], Decimal, Decimal]] = []
    subtotal = Decimal("0.00")
    for item, dish, allergens in items:
        unit_price = quantize_money(dish.price)
        line_total = quantize_money(unit_price * item.quantity)
        subtotal = quantize_money(subtotal + line_total)
        computed.append((item, dish, allergens, unit_price, line_total))
    return computed, subtotal


def compute_budget_status(
    *,
    budget: Decimal | None,
    amount: Decimal,
) -> tuple[bool, Decimal | None]:
    """Return `(exceeds_budget, budget_remaining)` using exact `Decimal` arithmetic.

    - `budget is None` -> `(False, None)`.
    - `amount <= budget` -> `(False, budget - amount)`.
    - `amount > budget` -> `(True, budget - amount)` (negative remaining).
    """
    if budget is None:
        return False, None
    norm_budget = quantize_money(budget)
    norm_amount = quantize_money(amount)
    remaining = quantize_money(norm_budget - norm_amount)
    return norm_amount > norm_budget, remaining


def _empty_cart_response(*, budget: Decimal | None = None) -> CartResponse:
    exceeds_budget, budget_remaining = compute_budget_status(
        budget=budget, amount=Decimal("0.00")
    )
    return CartResponse(
        id=None,
        restaurant_id=None,
        restaurant_name=None,
        restaurant_is_open=None,
        status="active",
        version=0,
        items=[],
        subtotal=0.0,
        exceeds_budget=exceeds_budget,
        budget_remaining=float(budget_remaining) if budget_remaining is not None else None,
        currency="INR",
        updated_at=None,
    )


def _build_cart_response(
    cart: Cart,
    restaurant: Restaurant | None,
    items: list[tuple[CartItem, Dish, list[str]]],
    *,
    budget: Decimal | None = None,
) -> CartResponse:
    computed, subtotal = compute_cart_totals(items)
    exceeds_budget, budget_remaining = compute_budget_status(
        budget=budget, amount=subtotal
    )
    response_items = [
        CartItemResponse(
            id=item.id,
            dish_id=dish.id,
            dish_name=dish.name,
            veg_type=dish.veg_type,
            jain_friendly=dish.jain_friendly,
            allergens=allergens,
            quantity=item.quantity,
            unit_price=float(unit_price),
            line_total=float(line_total),
        )
        for item, dish, allergens, unit_price, line_total in computed
    ]
    return CartResponse(
        id=cart.id,
        restaurant_id=cart.restaurant_id,
        restaurant_name=restaurant.name if restaurant is not None else None,
        restaurant_is_open=restaurant.is_open if restaurant is not None else None,
        status="active",
        version=cart.version,
        items=response_items,
        subtotal=float(subtotal),
        exceeds_budget=exceeds_budget,
        budget_remaining=float(budget_remaining) if budget_remaining is not None else None,
        currency="INR",
        updated_at=to_utc(cart.updated_at),
    )


def validate_diet_and_allergens(
    *,
    diet: str,
    user_allergens: set[str],
    dish: Dish,
    dish_allergens: list[str],
) -> None:
    """Enforce dietary category and independent allergen exclusion rules."""
    if diet == "veg" and dish.veg_type != "veg":
        raise DietaryRestrictionError(
            "This dish violates your vegetarian dietary preference.",
            code="DIET_VIOLATION",
            details={"diet": diet, "dish_id": dish.id, "veg_type": dish.veg_type},
        )
    if diet == "jain" and (dish.veg_type != "veg" or not dish.jain_friendly):
        raise DietaryRestrictionError(
            "This dish violates your Jain dietary preference.",
            code="DIET_VIOLATION",
            details={
                "diet": diet,
                "dish_id": dish.id,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
            },
        )
    if diet == "eggetarian" and dish.veg_type not in ("veg", "egg"):
        raise DietaryRestrictionError(
            "This dish violates your eggetarian dietary preference.",
            code="DIET_VIOLATION",
            details={"diet": diet, "dish_id": dish.id, "veg_type": dish.veg_type},
        )
    # Allergen exclusions apply independently for EVERY diet (including jain and nonveg).
    conflicting = sorted(user_allergens & set(dish_allergens))
    if conflicting:
        joined = ", ".join(conflicting)
        raise DietaryRestrictionError(
            f"This dish contains allergen(s) excluded by your profile: {joined}.",
            code="ALLERGEN_VIOLATION",
            details={"dish_id": dish.id, "conflicting_allergens": conflicting},
        )


_validate_diet_and_allergens = validate_diet_and_allergens


def _check_expected_version(cart: Cart, expected_version: int | None) -> None:
    if expected_version is not None and cart.version != expected_version:
        raise CartConflictError(
            f"Cart version conflict: expected {expected_version}, current version is {cart.version}.",
            code="CART_VERSION_CONFLICT",
            details={
                "expected_version": expected_version,
                "current_version": cart.version,
            },
        )


def _effective_timestamp(cart: Cart, now: datetime | None) -> datetime:
    current = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    return current if current >= cart.created_at else cart.created_at


def _load_response_or_empty(session: Session, user_id: UUID) -> CartResponse:
    budget = cart_repository.get_user_budget(session, user_id)
    view = cart_repository.get_active_cart_view(session, user_id)
    if view is None:
        return _empty_cart_response(budget=budget)
    cart, restaurant, items = view
    return _build_cart_response(cart, restaurant, items, budget=budget)


def get_cart(session: Session, user_id: UUID) -> CartResponse:
    """Retrieve the authenticated user's active cart without creating records on read."""
    return _load_response_or_empty(session, user_id)


def add_item(
    session: Session,
    user_id: UUID,
    *,
    dish_id: str,
    quantity: int,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> CartResponse:
    """Validate availability, diet/allergens, and single-restaurant rules, then add/increment item."""
    cleaned_dish_id = dish_id.strip()
    if not cleaned_dish_id:
        raise DishNotFoundError("Dish not found.")
    if not (1 <= quantity <= MAX_ITEM_QUANTITY):
        raise ValueError(f"quantity must be between 1 and {MAX_ITEM_QUANTITY}.")

    try:
        dish_data = cart_repository.get_dish_with_restaurant_and_allergens(
            session, cleaned_dish_id
        )
        if dish_data is None:
            raise DishNotFoundError("Dish not found.")
        dish, restaurant, dish_allergens = dish_data

        if not restaurant.is_active:
            raise DishNotFoundError(
                "Dish not found.",
                code="RESTAURANT_INACTIVE",
                details={"dish_id": dish.id, "restaurant_id": restaurant.id},
            )
        if not dish.is_available:
            raise DishNotFoundError(
                "Dish not found.",
                code="DISH_NOT_FOUND",
                details={"dish_id": dish.id, "restaurant_id": restaurant.id},
            )
        if not restaurant.is_open:
            raise CartConflictError(
                "Restaurant is currently closed and not accepting orders.",
                code="RESTAURANT_CLOSED",
                details={"restaurant_id": restaurant.id},
            )

        profile_data = cart_repository.get_user_diet_and_allergens(session, user_id)
        if profile_data is None:
            raise ProfileNotFoundError("User profile not found.")
        diet, user_allergens = profile_data

        _validate_diet_and_allergens(
            diet=diet,
            user_allergens=user_allergens,
            dish=dish,
            dish_allergens=dish_allergens,
        )

        cart = cart_repository.get_active_cart_by_user(session, user_id, for_update=True)
        if cart is None:
            if expected_version is not None:
                raise CartConflictError(
                    f"Cart version conflict: expected {expected_version}, no active cart exists.",
                    code="CART_VERSION_CONFLICT",
                    details={"expected_version": expected_version, "current_version": 0},
                )
            cart = cart_repository.create_active_cart(
                session, user_id, restaurant_id=restaurant.id
            )
            ts = _effective_timestamp(cart, now)
        else:
            _check_expected_version(cart, expected_version)
            if cart.restaurant_id is not None and cart.restaurant_id != restaurant.id:
                raise CartConflictError(
                    "Cart already contains items from another restaurant. "
                    "Clear your cart before adding items from a different restaurant.",
                    code="CROSS_RESTAURANT_CART",
                    details={
                        "cart_restaurant_id": cart.restaurant_id,
                        "requested_restaurant_id": restaurant.id,
                    },
                )
            ts = _effective_timestamp(cart, now)
            if cart.restaurant_id is None:
                cart.restaurant_id = restaurant.id
            cart.version += 1
            cart.updated_at = ts
            session.flush()

        existing_item = cart_repository.get_cart_item_by_cart_and_dish(
            session, cart.id, dish.id
        )
        if existing_item is not None:
            new_qty = existing_item.quantity + quantity
            if new_qty > MAX_ITEM_QUANTITY:
                raise CartConflictError(
                    f"Item quantity cannot exceed {MAX_ITEM_QUANTITY}.",
                    code="QUANTITY_LIMIT_EXCEEDED",
                    details={
                        "dish_id": dish.id,
                        "max_quantity": MAX_ITEM_QUANTITY,
                        "requested_quantity": new_qty,
                    },
                )
            cart_repository.update_cart_item_quantity(session, existing_item, new_qty, ts)
        else:
            cart_repository.add_cart_item(
                session,
                cart_id=cart.id,
                restaurant_id=restaurant.id,
                dish_id=dish.id,
                quantity=quantity,
            )

        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise CartConflictError("Cart update conflicted with another request.") from exc
    except Exception:
        session.rollback()
        raise

    return _load_response_or_empty(session, user_id)


def update_item_quantity(
    session: Session,
    user_id: UUID,
    item_id: UUID,
    *,
    quantity: int,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> CartResponse:
    """Update quantity for an item in the authenticated user's active cart."""
    if not (1 <= quantity <= MAX_ITEM_QUANTITY):
        raise ValueError(f"quantity must be between 1 and {MAX_ITEM_QUANTITY}.")

    try:
        cart = cart_repository.get_active_cart_by_user(session, user_id, for_update=True)
        if cart is None:
            raise CartItemNotFoundError("Cart item not found.")

        _check_expected_version(cart, expected_version)
        item = cart_repository.get_cart_item_by_id(session, cart.id, item_id)
        if item is None:
            raise CartItemNotFoundError("Cart item not found.")

        # Revalidate dish availability, restaurant active/open state, diet, and allergens
        # strictly when INCREASING quantity. Decreases remain allowed so users can remove
        # or reduce stale items after availability or profile changes.
        if quantity > item.quantity:
            dish_data = cart_repository.get_dish_with_restaurant_and_allergens(
                session, item.dish_id
            )
            if dish_data is None:
                raise DishNotFoundError("Dish not found.")
            dish, restaurant, dish_allergens = dish_data
            if not restaurant.is_active:
                raise DishNotFoundError(
                    "Dish not found.",
                    code="RESTAURANT_INACTIVE",
                    details={"dish_id": dish.id, "restaurant_id": restaurant.id},
                )
            if not dish.is_available:
                raise DishNotFoundError(
                    "Dish not found.",
                    code="DISH_NOT_FOUND",
                    details={"dish_id": dish.id, "restaurant_id": restaurant.id},
                )
            if not restaurant.is_open:
                raise CartConflictError(
                    "Restaurant is currently closed and not accepting orders.",
                    code="RESTAURANT_CLOSED",
                    details={"restaurant_id": restaurant.id},
                )
            profile_data = cart_repository.get_user_diet_and_allergens(session, user_id)
            if profile_data is None:
                raise ProfileNotFoundError("User profile not found.")
            diet, user_allergens = profile_data
            validate_diet_and_allergens(
                diet=diet,
                user_allergens=user_allergens,
                dish=dish,
                dish_allergens=dish_allergens,
            )

        ts = _effective_timestamp(cart, now)
        cart_repository.update_cart_item_quantity(session, item, quantity, ts)
        cart.version += 1
        cart.updated_at = ts
        session.flush()
        session.commit()
    except Exception:
        session.rollback()
        raise

    return _load_response_or_empty(session, user_id)


def remove_item(
    session: Session,
    user_id: UUID,
    item_id: UUID,
    *,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> CartResponse:
    """Remove an item from the user's active cart, resetting restaurant_id if now empty."""
    try:
        cart = cart_repository.get_active_cart_by_user(session, user_id, for_update=True)
        if cart is None:
            raise CartItemNotFoundError("Cart item not found.")

        _check_expected_version(cart, expected_version)
        item = cart_repository.get_cart_item_by_id(session, cart.id, item_id)
        if item is None:
            raise CartItemNotFoundError("Cart item not found.")

        cart_repository.delete_cart_item(session, item)
        remaining = cart_repository.count_cart_items(session, cart.id)
        if remaining == 0:
            cart.restaurant_id = None
        cart.version += 1
        cart.updated_at = _effective_timestamp(cart, now)
        session.flush()
        session.commit()
    except Exception:
        session.rollback()
        raise

    return _load_response_or_empty(session, user_id)


def clear_cart(
    session: Session,
    user_id: UUID,
    *,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> CartResponse:
    """Clear all items from the user's active cart while keeping the cart active and valid."""
    try:
        cart = cart_repository.get_active_cart_by_user(session, user_id, for_update=True)
        if cart is None:
            if expected_version is not None:
                raise CartConflictError(
                    f"Cart version conflict: expected {expected_version}, no active cart exists."
                )
            budget = cart_repository.get_user_budget(session, user_id)
            return _empty_cart_response(budget=budget)

        _check_expected_version(cart, expected_version)
        cart_repository.delete_all_cart_items(session, cart.id)
        cart.restaurant_id = None
        cart.version += 1
        cart.updated_at = _effective_timestamp(cart, now)
        session.flush()
        session.commit()
    except Exception:
        session.rollback()
        raise

    return _load_response_or_empty(session, user_id)
