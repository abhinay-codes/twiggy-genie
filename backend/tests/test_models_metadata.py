"""Metadata-level verification of all 15 ORM models, types, FKs, and indexes."""

from __future__ import annotations

import warnings

from sqlalchemy import CHAR, DateTime, Numeric, Time, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import configure_mappers

from app.models import Base

EXPECTED_TABLES = {
    "restaurants",
    "dishes",
    "allergens",
    "dish_allergens",
    "users",
    "user_profiles",
    "user_profile_allergens",
    "auth_tokens",
    "carts",
    "cart_items",
    "order_previews",
    "orders",
    "order_items",
    "agent_conversations",
    "agent_pending_previews",
}


def test_all_15_tables_registered_and_no_extra_tables() -> None:
    assert set(Base.metadata.tables.keys()) == EXPECTED_TABLES


def test_mappers_configure_without_warnings() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        configure_mappers()
    sa_warnings = [w for w in caught if "SAWarning" in w.category.__name__]
    assert sa_warnings == [], f"Unexpected SQLAlchemy warnings: {[str(w.message) for w in sa_warnings]}"


def test_no_unique_constraint_on_dish_restaurant_and_name() -> None:
    dishes = Base.metadata.tables["dishes"]
    for constraint in dishes.constraints:
        if isinstance(constraint, UniqueConstraint):
            cols = {c.name for c in constraint.columns}
            assert cols != {"restaurant_id", "name"}, (
                "dishes must NOT have UNIQUE(restaurant_id, name)"
            )


def test_key_column_types_match_physical_schema() -> None:
    tables = Base.metadata.tables
    assert isinstance(tables["users"].c.id.type, PG_UUID)
    assert isinstance(tables["carts"].c.id.type, PG_UUID)
    assert isinstance(tables["orders"].c.id.type, PG_UUID)
    assert isinstance(tables["dishes"].c.price.type, Numeric)
    assert isinstance(tables["orders"].c.total_amount.type, Numeric)
    assert isinstance(tables["restaurants"].c.rating.type, Numeric)
    assert isinstance(tables["restaurants"].c.open_time.type, Time)
    assert isinstance(tables["restaurants"].c.close_time.type, Time)
    assert isinstance(tables["auth_tokens"].c.token_hash.type, CHAR)
    assert isinstance(tables["order_previews"].c.token_hash.type, CHAR)
    assert isinstance(tables["order_previews"].c.items_snapshot.type, JSONB)
    assert isinstance(tables["order_items"].c.allergens_snapshot.type, JSONB)
    assert isinstance(tables["orders"].c.created_at.type, DateTime)
    assert tables["orders"].c.created_at.type.timezone is True


def test_composite_foreign_keys_and_partial_indexes_present() -> None:
    tables = Base.metadata.tables

    cart_unique_names = {c.name for c in tables["carts"].constraints if c.name}
    assert "uq_carts_id_restaurant" in cart_unique_names
    assert "uq_carts_id_user_restaurant" in cart_unique_names

    cart_index_names = {idx.name for idx in tables["carts"].indexes}
    assert "uq_carts_one_active_per_user" in cart_index_names

    cart_item_fk_names = {fk.name for fk in tables["cart_items"].foreign_key_constraints}
    assert {"fk_cart_items_cart_restaurant", "fk_cart_items_dish_restaurant"} <= cart_item_fk_names

    preview_fk_names = {fk.name for fk in tables["order_previews"].foreign_key_constraints}
    assert "fk_order_previews_cart_user_rest" in preview_fk_names

    order_fk_names = {fk.name for fk in tables["orders"].foreign_key_constraints}
    assert {"fk_orders_preview_user_rest", "fk_orders_preview_full"} <= order_fk_names
