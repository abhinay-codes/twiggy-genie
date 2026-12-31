"""Deterministic dish resolution, pre-mutation validation, and grounded cart/preview formatters.

All items, quantities, prices, fees, taxes, totals, and ETAs come strictly from
verified MCP outputs (`view_cart`, `add_to_cart`, `preview_order`).
Never accepts LLM-invented dish IDs and never exposes confirmation secrets.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent.prompts import (
    contains_injection_pattern,
    neutralize_untrusted_text,
    sanitize_catalog_label,
)

MAX_ITEM_QUANTITY = 100


def resolve_dish_from_menu(
    *,
    menu_results: list[dict[str, Any]],
    dish_id: str | None = None,
    dish_query: str | None = None,
    item_index: int | None = None,
    refers_to_last_dish: bool = False,
    selected_restaurant_id: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve a target dish strictly against verified `menu_results`.

    Returns `(dish, clarification_or_error_message)`.
    Never invents dish IDs and never resolves against an unrelated restaurant's menu.
    """
    scoped_menu = list(menu_results)
    if selected_restaurant_id:
        target_rest = str(selected_restaurant_id).strip().upper()
        scoped_menu = [
            d
            for d in scoped_menu
            if not d.get("restaurant_id")
            or str(d.get("restaurant_id")).strip().upper() == target_rest
        ]

    if not scoped_menu:
        return None, (
            "I don't have a matching restaurant menu loaded yet. Ask me to show a "
            "restaurant's menu before referring to a dish."
        )

    if refers_to_last_dish:
        return scoped_menu[-1], None

    if item_index is not None:
        if 1 <= item_index <= len(scoped_menu):
            return scoped_menu[item_index - 1], None
        return None, (
            f"There are only {len(scoped_menu)} dish(es) in the current menu results. "
            "Which dish number would you like?"
        )

    if dish_id:
        target_upper = dish_id.strip().upper()
        for dish in scoped_menu:
            if str(dish.get("id", "")).upper() == target_upper:
                return dish, None
        return None, (
            f"Dish '{dish_id}' isn't in the current verified menu results. "
            "Please ask to view the restaurant's menu or choose a listed dish."
        )

    if dish_query:
        q_lower = dish_query.strip().lower()
        exact = [d for d in scoped_menu if str(d.get("name", "")).strip().lower() == q_lower]
        if len(exact) == 1:
            return exact[0], None
        matches = exact if exact else [
            d for d in scoped_menu if q_lower in str(d.get("name", "")).lower()
        ]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            options = ", ".join(
                f"{neutralize_untrusted_text(str(d.get('name')))} ({d.get('id')})"
                for d in matches[:5]
            )
            return None, f"Multiple dishes match '{dish_query}': {options}. Which one would you like?"
        return None, (
            f"I couldn't find '{dish_query}' in the current menu results. "
            "Please choose a dish from the menu or search again."
        )

    if len(scoped_menu) == 1:
        return scoped_menu[0], None

    options = ", ".join(
        f"{idx}. {neutralize_untrusted_text(str(d.get('name')))} ({d.get('id')})"
        for idx, d in enumerate(scoped_menu[:5], start=1)
    )
    return None, f"Which dish did you mean? Here are the current options: {options}."


def resolve_cart_item_for_quantity_change(
    *,
    cart_items: list[dict[str, Any]],
    dish_id: str | None = None,
    dish_query: str | None = None,
    item_index: int | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve an existing item inside `view_cart` results for quantity increase."""
    if not cart_items:
        return None, "Your cart is currently empty. Add a dish first before changing its quantity."

    if item_index is not None:
        if 1 <= item_index <= len(cart_items):
            return cart_items[item_index - 1], None
        return None, f"Your cart only has {len(cart_items)} item(s). Which item did you mean?"

    if dish_id:
        target = dish_id.strip().upper()
        for item in cart_items:
            if str(item.get("dish_id", "")).upper() == target:
                return item, None
        return None, f"Dish '{dish_id}' is not currently in your cart."

    if dish_query:
        q_lower = dish_query.strip().lower()
        matches = [
            item
            for item in cart_items
            if q_lower in str(item.get("dish_name", "")).lower()
        ]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            names = ", ".join(
                f"{neutralize_untrusted_text(str(i.get('dish_name')))} ({i.get('dish_id')})"
                for i in matches[:5]
            )
            return None, f"Multiple cart items match '{dish_query}': {names}. Which one?"
        return None, f"I couldn't find '{dish_query}' in your cart."

    if len(cart_items) == 1:
        return cart_items[0], None

    names = ", ".join(
        f"{neutralize_untrusted_text(str(i.get('dish_name')))} ({i.get('dish_id')})"
        for i in cart_items[:5]
    )
    return None, f"Which item in your cart would you like to update: {names}?"


def validate_dish_before_add(
    *,
    dish: Mapping[str, Any],
    quantity: int,
    profile: Mapping[str, Any] | None,
    selected_restaurant: Mapping[str, Any] | None,
    current_cart: Mapping[str, Any] | None,
) -> tuple[str | None, list[str]]:
    """Pre-mutation safety check before calling MCP `add_to_cart`.

    Returns `(blocking_error_message, non_blocking_warnings)`.
    Backend services remain the final authoritative enforcement layer.
    """
    warnings: list[str] = []

    if not isinstance(quantity, int) or isinstance(quantity, bool) or not (1 <= quantity <= MAX_ITEM_QUANTITY):
        return f"Quantity must be a whole number between 1 and {MAX_ITEM_QUANTITY}.", warnings

    dish_id = str(dish.get("id") or dish.get("dish_id") or "").strip()
    if not dish_id:
        return "Selected dish is missing a valid dish ID.", warnings

    raw_name = str(dish.get("name") or dish.get("dish_name") or dish_id)
    if contains_injection_pattern(raw_name):
        return "That catalog entry contains unsafe instruction-like text and was blocked.", warnings

    price = dish.get("price")
    if price is None:
        price = dish.get("unit_price")
    if not isinstance(price, (int, float)) or price <= 0:
        return "Selected dish does not have a valid positive price.", warnings

    dish_rest_id = dish.get("restaurant_id")
    if selected_restaurant and selected_restaurant.get("id") and dish_rest_id:
        if str(dish_rest_id) != str(selected_restaurant["id"]):
            return (
                "That dish does not belong to the currently selected restaurant.",
                warnings,
            )

    if current_cart and current_cart.get("restaurant_id") and dish_rest_id:
        if str(current_cart["restaurant_id"]) != str(dish_rest_id):
            rest_name = neutralize_untrusted_text(str(current_cart.get("restaurant_name") or current_cart["restaurant_id"]))
            return (
                f"Your cart already contains items from {rest_name} ({current_cart['restaurant_id']}). "
                "Twiggy Genie allows items from only one restaurant per cart.",
                warnings,
            )

    # Authoritative profile diet & independent allergen exclusions.
    profile_diet = str(profile.get("diet", "nonveg")).lower() if profile else "nonveg"
    profile_allergens = {
        str(a).strip().lower()
        for a in (profile.get("allergens") or [])
        if str(a).strip()
    } if profile else set()

    veg_type = str(dish.get("veg_type", "")).lower()
    jain = bool(dish.get("jain_friendly", False))
    dish_allergens = {str(a).strip().lower() for a in (dish.get("allergens") or [])}

    if profile_diet == "jain" and (veg_type != "veg" or not jain):
        return "That dish does not meet your Jain dietary requirement.", warnings
    if profile_diet == "veg" and veg_type != "veg":
        return "That dish does not meet your vegetarian dietary preference.", warnings
    if profile_diet == "eggetarian" and veg_type not in ("veg", "egg"):
        return "That dish does not meet your eggetarian dietary preference.", warnings

    conflicting = sorted(profile_allergens & dish_allergens)
    if conflicting:
        return (
            f"I cannot add that dish because it contains allergen(s) excluded by your profile: {', '.join(conflicting)}.",
            warnings,
        )

    # Non-blocking budget warning (consistent with Phase 4.2 backend rule).
    budget = profile.get("budget") if profile else None
    if isinstance(budget, (int, float)) and budget > 0:
        existing_subtotal = float(current_cart.get("subtotal", 0.0)) if current_cart else 0.0
        projected = existing_subtotal + (float(price) * quantity)
        if projected > float(budget):
            warnings.append(
                f"Note: projected cart subtotal (₹{projected:.2f}) exceeds your profile budget of ₹{float(budget):.2f}."
            )

    return None, warnings


def format_cart_response(
    cart: Mapping[str, Any],
    *,
    header: str | None = None,
    warnings: list[str] | None = None,
) -> str:
    """Format a strictly grounded cart message from verified MCP `view_cart` output."""
    items = list(cart.get("items") or [])
    parts: list[str] = []
    if header:
        parts.append(header)

    if not items:
        parts.append("Your cart is currently empty (subtotal: ₹0.00).")
    else:
        rest_name = sanitize_catalog_label(
            str(cart.get("restaurant_name") or cart.get("restaurant_id") or ""),
            fallback="[Restaurant name omitted for safety]",
        )
        lines = [f"Your cart from {rest_name} (version {cart.get('version', 0)}):"]
        for item in items:
            name = sanitize_catalog_label(str(item.get("dish_name", "")))
            lines.append(
                f"- {name} ({item.get('dish_id')}) × {item.get('quantity')} — "
                f"₹{float(item.get('unit_price', 0)):.2f} each = ₹{float(item.get('line_total', 0)):.2f}"
            )
        lines.append(f"Subtotal: ₹{float(cart.get('subtotal', 0)):.2f} {cart.get('currency', 'INR')}")
        if cart.get("exceeds_budget") is True and cart.get("budget_remaining") is not None:
            lines.append(
                f"Budget note: this exceeds your profile budget by ₹{abs(float(cart['budget_remaining'])):.2f}."
            )
        elif cart.get("budget_remaining") is not None:
            lines.append(
                f"Budget remaining: ₹{float(cart['budget_remaining']):.2f}."
            )
        parts.append("\n".join(lines))

    for w in warnings or []:
        parts.append(w)
    return "\n\n".join(parts)


def format_preview_response(preview: Mapping[str, Any]) -> str:
    """Format a strictly grounded checkout preview WITHOUT any confirmation tokens."""
    rest_name = sanitize_catalog_label(
        str(preview.get("restaurant_name") or preview.get("restaurant_id") or ""),
        fallback="[Restaurant name omitted for safety]",
    )
    lines = [f"Checkout Preview — {rest_name} (no order has been placed yet):"]
    for item in preview.get("items") or []:
        name = sanitize_catalog_label(str(item.get("dish_name", "")))
        lines.append(
            f"- {name} ({item.get('dish_id')}) × {item.get('quantity')} — "
            f"₹{float(item.get('unit_price', 0)):.2f} each = ₹{float(item.get('line_total', 0)):.2f}"
        )
    lines.append(f"Subtotal: ₹{float(preview.get('subtotal', 0)):.2f}")
    lines.append(f"Delivery fee: ₹{float(preview.get('delivery_fee', 0)):.2f}")
    lines.append(f"Tax: ₹{float(preview.get('tax_amount', 0)):.2f}")
    lines.append(f"Total: ₹{float(preview.get('total_amount', 0)):.2f} {preview.get('currency', 'INR')}")

    if preview.get("eta_minutes") is not None:
        source = preview.get("eta_source") or "estimate"
        lines.append(f"Estimated delivery ETA: {preview['eta_minutes']} min ({source}).")
    if preview.get("delivery_address"):
        lines.append(
            f"Delivery address: {neutralize_untrusted_text(str(preview['delivery_address']))}"
        )
    if preview.get("exceeds_budget") is True and preview.get("budget_remaining") is not None:
        lines.append(
            f"Budget note: this total exceeds your profile budget by ₹{abs(float(preview['budget_remaining'])):.2f}."
        )
    if preview.get("expires_at"):
        lines.append(f"This preview expires at {preview['expires_at']} and is not valid indefinitely.")

    parts = ["\n".join(lines)]
    if preview.get("requires_high_value_confirm") is True:
        parts.append(
            f"No order has been placed yet. High-value order notice: this total "
            f"(₹{float(preview.get('total_amount', 0)):.2f}) exceeds ₹2,000.00. "
            "Please review the items and total carefully. Reply \"Confirm\" or "
            "\"Yes, place the order\" to satisfy both order confirmation and the "
            "high-value warning, or reply \"No\" to cancel."
        )
    else:
        parts.append(
            "No order has been placed yet. Reply \"Confirm\" or \"Yes, place the order\" "
            "to place this order, or reply \"No\" to cancel."
        )
    return "\n\n".join(parts)
