"""Idempotent seed script for Twiggy Genie v1 catalog dataset.

Imports `restaurants.json` and `dishes.json` into:
- `restaurants`
- `dishes`
- `allergens`
- `dish_allergens`

Design guarantees:
- Preserves original source IDs (`R001`–`R120`, `D0001`–`D3000`) and raw text verbatim.
- Validates every record strictly and fails fast on invalid data instead of skipping.
- Runs inside a single database transaction using idempotent upserts.
- Never deletes transactional data (`users`, `carts`, `orders`, etc.).
- Never modifies raw dataset files.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
DEFAULT_DATA_DIR = REPO_ROOT / "dataset" / "raw"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.core.database import create_db_engine, create_session_factory  # noqa: E402
from app.models import Allergen, Dish, DishAllergen, Restaurant  # noqa: E402

OPEN_HOURS_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")
VALID_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
REQUIRED_RESTAURANT_KEYS = frozenset(
    {
        "id",
        "name",
        "city",
        "cuisine",
        "description",
        "lat",
        "lng",
        "rating",
        "open_hours",
        "is_open",
        "price_band",
    }
)
REQUIRED_DISH_KEYS = frozenset(
    {
        "id",
        "restaurant_id",
        "name",
        "veg_type",
        "jain_friendly",
        "spice_level",
        "allergens",
        "price",
        "prep_minutes",
        "rating",
    }
)


class SeedValidationError(ValueError):
    """Raised when source dataset records fail validation."""


@dataclass(frozen=True)
class SeedSummary:
    """Counts verified after a seed run."""

    restaurants_total: int
    dishes_total: int
    allergens_total: int
    dish_allergens_total: int
    orphan_dishes: int
    dishes_per_restaurant_min: int
    dishes_per_restaurant_max: int


def parse_open_hours(value: str, restaurant_id: str) -> tuple[time, time]:
    """Parse `HH:MM-HH:MM` into `(open_time, close_time)` supporting overnight windows."""
    if not isinstance(value, str):
        raise SeedValidationError(f"Restaurant {restaurant_id}: open_hours must be a string.")
    match = OPEN_HOURS_RE.match(value.strip())
    if not match:
        raise SeedValidationError(
            f"Restaurant {restaurant_id}: invalid open_hours format {value!r}."
        )
    oh, om, ch, cm = (int(g) for g in match.groups())
    try:
        open_t = time(hour=oh, minute=om)
        close_t = time(hour=ch, minute=cm)
    except ValueError as exc:
        raise SeedValidationError(
            f"Restaurant {restaurant_id}: invalid clock time in open_hours {value!r}."
        ) from exc
    if open_t == close_t:
        raise SeedValidationError(
            f"Restaurant {restaurant_id}: open_time and close_time cannot be equal ({value!r})."
        )
    return open_t, close_t


def _to_decimal(value: Any, field: str, rec_id: str, places: str | None = None) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise SeedValidationError(f"{rec_id}: {field} must be numeric, got {type(value).__name__}.")
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise SeedValidationError(f"{rec_id}: {field} is not a valid decimal: {value!r}.") from exc
    if not dec.is_finite():
        raise SeedValidationError(f"{rec_id}: {field} must be finite, got {value!r}.")
    if places is not None:
        dec = dec.quantize(Decimal(places))
    return dec


def _format_allergen_display_name(code: str) -> str:
    return " ".join(part.capitalize() for part in code.split("_"))


def validate_and_prepare_restaurants(raw_rows: Any) -> list[dict[str, Any]]:
    """Validate raw restaurant JSON rows and transform them for upsert."""
    if not isinstance(raw_rows, list) or not raw_rows:
        raise SeedValidationError("restaurants.json must be a non-empty JSON array.")

    prepared: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    errors: list[str] = []

    for idx, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            errors.append(f"restaurants[{idx}]: expected object, got {type(row).__name__}.")
            continue
        missing = REQUIRED_RESTAURANT_KEYS - row.keys()
        if missing:
            errors.append(f"restaurants[{idx}]: missing keys {sorted(missing)}.")
            continue

        rid = row["id"]
        if not isinstance(rid, str) or not rid.strip():
            errors.append(f"restaurants[{idx}]: invalid id {rid!r}.")
            continue
        if rid in seen_ids:
            errors.append(f"restaurants[{idx}]: duplicate id {rid!r}.")
            continue
        seen_ids.add(rid)

        try:
            for str_field in ("name", "city", "cuisine"):
                val = row[str_field]
                if not isinstance(val, str) or not val.strip():
                    raise SeedValidationError(f"{rid}: {str_field} must be a non-empty string.")
            if not isinstance(row["description"], str):
                raise SeedValidationError(f"{rid}: description must be a string.")
            if not isinstance(row["is_open"], bool):
                raise SeedValidationError(f"{rid}: is_open must be boolean.")
            price_band = row["price_band"]
            if isinstance(price_band, bool) or not isinstance(price_band, int) or not (1 <= price_band <= 4):
                raise SeedValidationError(f"{rid}: price_band must be an int in 1..4, got {price_band!r}.")

            lat = _to_decimal(row["lat"], "lat", rid)
            lng = _to_decimal(row["lng"], "lng", rid)
            if not (Decimal("-90") <= lat <= Decimal("90")):
                raise SeedValidationError(f"{rid}: lat out of bounds ({lat}).")
            if not (Decimal("-180") <= lng <= Decimal("180")):
                raise SeedValidationError(f"{rid}: lng out of bounds ({lng}).")

            rating = _to_decimal(row["rating"], "rating", rid, "0.1")
            if not (Decimal("0.0") <= rating <= Decimal("5.0")):
                raise SeedValidationError(f"{rid}: rating out of bounds ({rating}).")

            open_t, close_t = parse_open_hours(row["open_hours"], rid)
        except SeedValidationError as exc:
            errors.append(str(exc))
            continue

        prepared.append(
            {
                "id": rid,
                "name": row["name"],
                "city": row["city"],
                "cuisine": row["cuisine"],
                "description": row["description"],  # preserved verbatim (untrusted data)
                "lat": lat,
                "lng": lng,
                "rating": rating,
                "open_time": open_t,
                "close_time": close_t,
                "is_open": row["is_open"],
                "price_band": price_band,
                "is_active": True,
            }
        )

    if errors:
        raise SeedValidationError("Restaurant validation failed:\n  - " + "\n  - ".join(errors))
    return prepared


def validate_and_prepare_dishes(
    raw_rows: Any, valid_restaurant_ids: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[dict[str, str]]]:
    """Validate raw dish JSON rows and return `(dishes, allergens, dish_allergens)`."""
    if not isinstance(raw_rows, list) or not raw_rows:
        raise SeedValidationError("dishes.json must be a non-empty JSON array.")

    prepared_dishes: list[dict[str, Any]] = []
    dish_allergen_links: list[dict[str, str]] = []
    allergen_codes: set[str] = set()
    seen_ids: set[str] = set()
    errors: list[str] = []

    for idx, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            errors.append(f"dishes[{idx}]: expected object, got {type(row).__name__}.")
            continue
        missing = REQUIRED_DISH_KEYS - row.keys()
        if missing:
            errors.append(f"dishes[{idx}]: missing keys {sorted(missing)}.")
            continue

        did = row["id"]
        if not isinstance(did, str) or not did.strip():
            errors.append(f"dishes[{idx}]: invalid id {did!r}.")
            continue
        if did in seen_ids:
            errors.append(f"dishes[{idx}]: duplicate id {did!r}.")
            continue
        seen_ids.add(did)

        try:
            rid = row["restaurant_id"]
            if not isinstance(rid, str) or rid not in valid_restaurant_ids:
                raise SeedValidationError(f"{did}: orphan or invalid restaurant_id {rid!r}.")

            name = row["name"]
            if not isinstance(name, str) or not name.strip():
                raise SeedValidationError(f"{did}: name must be a non-empty string.")

            veg_type = row["veg_type"]
            if veg_type not in VALID_VEG_TYPES:
                raise SeedValidationError(f"{did}: invalid veg_type {veg_type!r}.")

            jain = row["jain_friendly"]
            if not isinstance(jain, bool):
                raise SeedValidationError(f"{did}: jain_friendly must be boolean.")
            if jain and veg_type != "veg":
                raise SeedValidationError(f"{did}: jain_friendly=true requires veg_type='veg'.")

            spice = row["spice_level"]
            if isinstance(spice, bool) or not isinstance(spice, int) or not (0 <= spice <= 5):
                raise SeedValidationError(f"{did}: spice_level must be an int in 0..5, got {spice!r}.")

            price = _to_decimal(row["price"], "price", did, "0.01")
            if price <= Decimal("0"):
                raise SeedValidationError(f"{did}: price must be > 0, got {price}.")

            prep = row["prep_minutes"]
            if isinstance(prep, bool) or not isinstance(prep, int) or prep <= 0:
                raise SeedValidationError(f"{did}: prep_minutes must be an int > 0, got {prep!r}.")

            rating = _to_decimal(row["rating"], "rating", did, "0.1")
            if not (Decimal("0.0") <= rating <= Decimal("5.0")):
                raise SeedValidationError(f"{did}: rating out of bounds ({rating}).")

            raw_allergens = row["allergens"]
            if not isinstance(raw_allergens, list):
                raise SeedValidationError(f"{did}: allergens must be a list.")
            normalized_allergens: set[str] = set()
            for item in raw_allergens:
                if not isinstance(item, str) or not item.strip():
                    raise SeedValidationError(f"{did}: invalid allergen entry {item!r}.")
                code = item.strip().lower()
                normalized_allergens.add(code)
        except SeedValidationError as exc:
            errors.append(str(exc))
            continue

        prepared_dishes.append(
            {
                "id": did,
                "restaurant_id": rid,
                "name": name,
                "veg_type": veg_type,
                "jain_friendly": jain,
                "spice_level": spice,
                "price": price,
                "prep_minutes": prep,
                "rating": rating,
                "is_available": True,
            }
        )
        for code in sorted(normalized_allergens):
            allergen_codes.add(code)
            dish_allergen_links.append({"dish_id": did, "allergen_code": code})

    if errors:
        raise SeedValidationError("Dish validation failed:\n  - " + "\n  - ".join(errors))

    prepared_allergens = [
        {"code": code, "display_name": _format_allergen_display_name(code)}
        for code in sorted(allergen_codes)
    ]
    return prepared_dishes, prepared_allergens, dish_allergen_links


def seed_database(session: Session, data_dir: Path = DEFAULT_DATA_DIR) -> SeedSummary:
    """Validate and idempotently seed catalog tables inside the given session's transaction."""
    restaurants_path = data_dir / "restaurants.json"
    dishes_path = data_dir / "dishes.json"
    if not restaurants_path.is_file():
        raise FileNotFoundError(f"Missing dataset file: {restaurants_path}")
    if not dishes_path.is_file():
        raise FileNotFoundError(f"Missing dataset file: {dishes_path}")

    raw_restaurants = json.loads(restaurants_path.read_text(encoding="utf-8"))
    raw_dishes = json.loads(dishes_path.read_text(encoding="utf-8"))

    restaurants = validate_and_prepare_restaurants(raw_restaurants)
    valid_restaurant_ids = {r["id"] for r in restaurants}
    dishes, allergens, dish_allergens = validate_and_prepare_dishes(
        raw_dishes, valid_restaurant_ids
    )

    # 1. Upsert allergens (canonical lookup vocabulary).
    allergen_stmt = pg_insert(Allergen).values(allergens)
    allergen_stmt = allergen_stmt.on_conflict_do_nothing(index_elements=[Allergen.code])
    session.execute(allergen_stmt)

    # 2. Upsert restaurants preserving original IDs and verbatim descriptions.
    rest_stmt = pg_insert(Restaurant).values(restaurants)
    rest_stmt = rest_stmt.on_conflict_do_update(
        index_elements=[Restaurant.id],
        set_={
            "name": rest_stmt.excluded.name,
            "city": rest_stmt.excluded.city,
            "cuisine": rest_stmt.excluded.cuisine,
            "description": rest_stmt.excluded.description,
            "lat": rest_stmt.excluded.lat,
            "lng": rest_stmt.excluded.lng,
            "rating": rest_stmt.excluded.rating,
            "open_time": rest_stmt.excluded.open_time,
            "close_time": rest_stmt.excluded.close_time,
            "is_open": rest_stmt.excluded.is_open,
            "price_band": rest_stmt.excluded.price_band,
            "is_active": rest_stmt.excluded.is_active,
            "updated_at": func.now(),
        },
    )
    session.execute(rest_stmt)

    # 3. Upsert dishes preserving original IDs.
    dish_stmt = pg_insert(Dish).values(dishes)
    dish_stmt = dish_stmt.on_conflict_do_update(
        index_elements=[Dish.id],
        set_={
            "restaurant_id": dish_stmt.excluded.restaurant_id,
            "name": dish_stmt.excluded.name,
            "veg_type": dish_stmt.excluded.veg_type,
            "jain_friendly": dish_stmt.excluded.jain_friendly,
            "spice_level": dish_stmt.excluded.spice_level,
            "price": dish_stmt.excluded.price,
            "prep_minutes": dish_stmt.excluded.prep_minutes,
            "rating": dish_stmt.excluded.rating,
            "is_available": dish_stmt.excluded.is_available,
            "updated_at": func.now(),
        },
    )
    session.execute(dish_stmt)

    # 4. Sync dish_allergens cleanly for seeded dishes only (never touches user/order tables).
    seeded_dish_ids = [d["id"] for d in dishes]
    desired_by_dish: dict[str, set[str]] = {did: set() for did in seeded_dish_ids}
    for link in dish_allergens:
        desired_by_dish[link["dish_id"]].add(link["allergen_code"])

    if dish_allergens:
        link_stmt = pg_insert(DishAllergen).values(dish_allergens)
        link_stmt = link_stmt.on_conflict_do_nothing(
            index_elements=[DishAllergen.dish_id, DishAllergen.allergen_code]
        )
        session.execute(link_stmt)

    existing_links = session.execute(
        select(DishAllergen.dish_id, DishAllergen.allergen_code).where(
            DishAllergen.dish_id.in_(seeded_dish_ids)
        )
    ).all()
    for did, code in existing_links:
        if code not in desired_by_dish[did]:
            session.execute(
                delete(DishAllergen).where(
                    DishAllergen.dish_id == did,
                    DishAllergen.allergen_code == code,
                )
            )

    session.flush()

    # 5. Post-seed integrity verification.
    restaurants_total = session.scalar(select(func.count()).select_from(Restaurant)) or 0
    dishes_total = session.scalar(select(func.count()).select_from(Dish)) or 0
    allergens_total = session.scalar(select(func.count()).select_from(Allergen)) or 0
    dish_allergens_total = session.scalar(select(func.count()).select_from(DishAllergen)) or 0

    orphan_dishes = (
        session.scalar(
            select(func.count())
            .select_from(Dish)
            .outerjoin(Restaurant, Dish.restaurant_id == Restaurant.id)
            .where(Restaurant.id.is_(None))
        )
        or 0
    )

    per_rest_rows = session.execute(
        select(Dish.restaurant_id, func.count(Dish.id)).group_by(Dish.restaurant_id)
    ).all()
    counts = Counter({rid: cnt for rid, cnt in per_rest_rows})
    min_per_rest = min(counts.values()) if counts else 0
    max_per_rest = max(counts.values()) if counts else 0

    return SeedSummary(
        restaurants_total=restaurants_total,
        dishes_total=dishes_total,
        allergens_total=allergens_total,
        dish_allergens_total=dish_allergens_total,
        orphan_dishes=orphan_dishes,
        dishes_per_restaurant_min=min_per_rest,
        dishes_per_restaurant_max=max_per_rest,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Idempotently seed Twiggy Genie catalog data.")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Directory containing restaurants.json and dishes.json.",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="Optional override database URL (defaults to Settings.database_url).",
    )
    args = parser.parse_args(argv)

    database_url = args.database_url or get_settings().database_url
    engine = create_db_engine(database_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as session:
            with session.begin():
                summary = seed_database(session, data_dir=args.data_dir)
    finally:
        engine.dispose()

    print("Seed completed successfully:")
    print(f"  restaurants: {summary.restaurants_total}")
    print(f"  dishes: {summary.dishes_total}")
    print(f"  allergens: {summary.allergens_total}")
    print(f"  dish_allergens: {summary.dish_allergens_total}")
    print(f"  orphan_dishes: {summary.orphan_dishes}")
    print(
        f"  dishes_per_restaurant: min={summary.dishes_per_restaurant_min}, "
        f"max={summary.dishes_per_restaurant_max}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
