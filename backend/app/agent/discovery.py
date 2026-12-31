"""Deterministic constraint enforcement, result validation, and grounded response builders.

All restaurant names, dish names, prices, open statuses, and prep times come
EXCLUSIVELY from verified MCP tool output. Nothing is ever fabricated.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.agent.intent import ExtractedIntent
from app.agent.prompts import contains_injection_pattern, neutralize_untrusted_text

_SPICE_BOUNDS: dict[str, tuple[int | None, int | None]] = {
    "mild": (None, 2),
    "medium": (2, 3),
    "spicy": (3, None),
    "less_spicy": (None, 2),
}


@dataclass(frozen=True, slots=True)
class EffectiveConstraints:
    """Merged request + authoritative profile constraints."""

    city: str | None
    cuisine: str | None
    veg_type: str | None
    jain_friendly: bool | None
    exclude_allergens: list[str]
    min_spice: int | None
    max_spice: int | None
    max_price: float | None
    max_eta_minutes: int | None
    diet_conflict_message: str | None
    notes: tuple[str, ...]


def resolve_effective_constraints(
    intent: ExtractedIntent,
    profile: Mapping[str, Any] | None,
    *,
    prior_menu: list[dict[str, Any]] | None = None,
) -> EffectiveConstraints:
    """Merge extracted preferences with authoritative profile restrictions.

    Rules:
    - Profile diet is authoritative and CANNOT be weakened by user prompt text.
    - Profile allergens are always unioned with request allergens (never removed).
    - Jain-friendly and allergen exclusions remain independent constraints.
    """
    notes: list[str] = []
    profile_diet = str(profile.get("diet", "nonveg")).lower() if profile else "nonveg"
    profile_allergens = {
        str(a).strip().lower()
        for a in (profile.get("allergens") or [])
        if str(a).strip()
    } if profile else set()
    req_allergens = {a.strip().lower() for a in intent.allergens if a.strip()}
    merged_allergens = sorted(profile_allergens | req_allergens)

    diet_conflict: str | None = None
    req_diet = intent.diet_preference

    # Enforce authoritative profile diet (refinements may only be stricter).
    veg_type: str | None = None
    jain_friendly: bool | None = None

    if profile_diet == "jain":
        veg_type = "veg"
        jain_friendly = True
        if req_diet in ("nonveg", "eggetarian"):
            diet_conflict = (
                "Your profile is set to Jain, so I cannot search for non-vegetarian or egg dishes."
            )
    elif profile_diet == "veg":
        veg_type = "veg"
        if req_diet in ("nonveg", "eggetarian"):
            diet_conflict = (
                "Your profile is set to vegetarian, so I cannot search for non-vegetarian or egg dishes."
            )
        elif req_diet == "jain":
            jain_friendly = True
    elif profile_diet == "eggetarian":
        if req_diet == "nonveg":
            diet_conflict = (
                "Your profile is set to eggetarian, so I cannot search for non-vegetarian dishes."
            )
        elif req_diet == "jain":
            veg_type = "veg"
            jain_friendly = True
        elif req_diet == "veg":
            veg_type = "veg"
        # Note: get_menu veg_type filter accepts one value; post-filter handles veg+egg safely.
    else:  # nonveg profile
        if req_diet == "jain":
            veg_type = "veg"
            jain_friendly = True
        elif req_diet == "veg":
            veg_type = "veg"
        elif req_diet == "eggetarian":
            pass  # post-filter enforces veg or egg

    if jain_friendly and merged_allergens:
        notes.append(
            "Jain-friendly and allergen exclusions are enforced separately."
        )

    # Preserve profile-city default for ordinary discovery requests,
    # but do not inject profile city when searching by an explicit restaurant name.
    city = intent.city
    if city is None and not intent.restaurant_query and profile and profile.get("city"):
        city = str(profile["city"]).strip() or None

    min_spice: int | None = None
    max_spice: int | None = None
    if intent.spice_preference is not None:
        min_spice, max_spice = _SPICE_BOUNDS[intent.spice_preference]
        if intent.spice_preference == "less_spicy" and prior_menu:
            prior_levels = [
                int(d["spice_level"])
                for d in prior_menu
                if isinstance(d.get("spice_level"), int)
            ]
            if prior_levels:
                target_max = max(0, max(prior_levels) - 1)
                max_spice = min(max_spice, target_max) if max_spice is not None else target_max

    max_price = intent.max_budget
    if (
        max_price is None
        and profile
        and profile.get("budget") is not None
        and intent.refers_to_previous_menu
    ):
        notes.append(
            f"Note: your saved budget is ₹{float(profile['budget']):.2f} (advisory only; "
            "specify a maximum price if you want a hard price filter)."
        )

    if intent.max_eta_minutes is not None:
        notes.append(
            f"Note: exact delivery ETA (<= {intent.max_eta_minutes} min) is only computed at checkout preview; "
            "showing results ordered by shortest prep time where available."
        )

    return EffectiveConstraints(
        city=city,
        cuisine=intent.cuisine,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        exclude_allergens=merged_allergens,
        min_spice=min_spice,
        max_spice=max_spice,
        max_price=max_price,
        max_eta_minutes=intent.max_eta_minutes,
        diet_conflict_message=diet_conflict,
        notes=tuple(notes),
    )


def validate_menu_items(
    items: list[dict[str, Any]],
    *,
    profile: Mapping[str, Any] | None,
    constraints: EffectiveConstraints,
    requested_diet: str | None = None,
) -> list[dict[str, Any]]:
    """Defense-in-depth post-filter ensuring every returned dish obeys profile & request rules."""
    profile_diet = str(profile.get("diet", "nonveg")).lower() if profile else "nonveg"
    excluded = set(constraints.exclude_allergens)
    valid: list[dict[str, Any]] = []

    for dish in items:
        veg_type = str(dish.get("veg_type", "")).lower()
        jain = bool(dish.get("jain_friendly", False))
        dish_allergens = {str(a).strip().lower() for a in (dish.get("allergens") or [])}
        price = dish.get("price")
        spice = dish.get("spice_level")

        # Authoritative profile diet check
        if profile_diet == "jain" and (veg_type != "veg" or not jain):
            continue
        if profile_diet == "veg" and veg_type != "veg":
            continue
        if profile_diet == "eggetarian" and veg_type not in ("veg", "egg"):
            continue

        # Stricter request diet check
        if constraints.jain_friendly and not jain:
            continue
        if constraints.veg_type is not None and veg_type != constraints.veg_type:
            continue
        if requested_diet == "eggetarian" and veg_type not in ("veg", "egg"):
            continue

        # Independent allergen exclusion check
        if excluded & dish_allergens:
            continue

        # Price and spice checks
        if constraints.max_price is not None and isinstance(price, (int, float)) and price > constraints.max_price:
            continue
        if constraints.min_spice is not None and isinstance(spice, int) and spice < constraints.min_spice:
            continue
        if constraints.max_spice is not None and isinstance(spice, int) and spice > constraints.max_spice:
            continue

        # Neutralize any unsafe text if present in untrusted dish fields
        safe_dish = dict(dish)
        if "name" in safe_dish and isinstance(safe_dish["name"], str):
            raw_name = safe_dish["name"]
            if contains_injection_pattern(raw_name):
                safe_dish["name"] = "[Catalog item name omitted for safety]"
            else:
                safe_dish["name"] = neutralize_untrusted_text(raw_name)
        valid.append(safe_dish)

    return valid


def sanitize_restaurants(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip any untrusted `description` field and neutralize names before display/state."""
    safe_list: list[dict[str, Any]] = []
    for row in items:
        safe_row = {k: v for k, v in row.items() if k != "description"}
        if "name" in safe_row and isinstance(safe_row["name"], str):
            raw_name = safe_row["name"]
            safe_row["name"] = (
                "[Restaurant name omitted for safety]"
                if contains_injection_pattern(raw_name)
                else neutralize_untrusted_text(raw_name)
            )
        safe_list.append(safe_row)
    return safe_list


def format_restaurant_response(
    restaurants: list[dict[str, Any]],
    constraints: EffectiveConstraints,
) -> str:
    """Build a strictly grounded response from verified `search_restaurants` results."""
    parts: list[str] = []
    if not restaurants:
        location = f" in {constraints.city}" if constraints.city else ""
        parts.append(f"I couldn't find any matching active restaurants{location}.")
    else:
        location = f" in {constraints.city}" if constraints.city else ""
        lines = [f"Here are matching restaurants{location}:"]
        for r in restaurants[:10]:
            status = "open" if r.get("is_open") else "currently closed"
            lines.append(
                f"- {r.get('name')} ({r.get('id')}) — {r.get('cuisine')}, "
                f"rating {r.get('rating')}, price band {r.get('price_band')}, {status}."
            )
        parts.append("\n".join(lines))
        parts.append("Ask me to show the menu for any of these restaurants.")

    for note in constraints.notes:
        parts.append(note)
    return "\n\n".join(parts)


def format_menu_response(
    restaurant_name: str,
    dishes: list[dict[str, Any]],
    constraints: EffectiveConstraints,
) -> str:
    """Build a strictly grounded response from verified `get_menu` results."""
    parts: list[str] = []
    safe_rest = neutralize_untrusted_text(restaurant_name)
    if not dishes:
        parts.append(
            f"I couldn't find any matching dishes at {safe_rest} that satisfy your constraints."
        )
    else:
        lines = [f"Here are matching dishes from {safe_rest}:"]
        for d in dishes[:10]:
            flags = [str(d.get("veg_type", ""))]
            if d.get("jain_friendly"):
                flags.append("Jain-friendly")
            allergens = d.get("allergens") or []
            allergen_str = f"allergens: {', '.join(allergens)}" if allergens else "no listed allergens"
            lines.append(
                f"- {d.get('name')} ({d.get('id')}) — ₹{d.get('price'):.2f}, "
                f"{', '.join(flags)}, spice {d.get('spice_level')}/5, "
                f"prep {d.get('prep_minutes')} min ({allergen_str})."
            )
        parts.append("\n".join(lines))

    for note in constraints.notes:
        parts.append(note)
    return "\n\n".join(parts)


def format_dish_info_response(
    dish: Mapping[str, Any],
    *,
    restaurant: Mapping[str, Any] | None = None,
) -> str:
    """Format strictly grounded read-only details for one verified dish from `menu_results`."""
    safe_name = neutralize_untrusted_text(str(dish.get("name") or dish.get("id") or "Dish"))
    dish_id = neutralize_untrusted_text(str(dish.get("id") or ""))
    header = f"{safe_name} ({dish_id})" if dish_id else safe_name
    if restaurant and restaurant.get("name"):
        safe_rest = neutralize_untrusted_text(str(restaurant["name"]))
        header = f"{header} at {safe_rest}"

    details: list[str] = []
    price = dish.get("price")
    if isinstance(price, (int, float)):
        details.append(f"Price: ₹{float(price):.2f}")
    veg_type = dish.get("veg_type")
    if veg_type:
        details.append(f"Type: {neutralize_untrusted_text(str(veg_type))}")
    jain = dish.get("jain_friendly")
    if isinstance(jain, bool):
        details.append(f"Jain-friendly: {'Yes' if jain else 'No'}")
    spice = dish.get("spice_level")
    if isinstance(spice, int):
        details.append(f"Spice level: {spice}/5")
    prep = dish.get("prep_minutes")
    if isinstance(prep, int):
        details.append(f"Prep time: {prep} min")
    allergens = list(dish.get("allergens") or [])
    if allergens:
        safe_allergens = ", ".join(neutralize_untrusted_text(str(a)) for a in allergens)
        details.append(f"Listed allergens: {safe_allergens}")
    else:
        details.append("Listed allergens: none listed (not guaranteed allergen-free)")

    if jain is True:
        details.append("Note: Jain-friendly and allergen exclusions are separate checks.")

    return f"{header}\n" + "\n".join(f"- {line}" for line in details)
