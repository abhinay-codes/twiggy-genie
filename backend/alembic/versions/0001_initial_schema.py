"""Initial Twiggy Genie PostgreSQL schema (all 13 tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-26 23:05:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. allergens
    op.create_table(
        "allergens",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "code = lower(code) AND btrim(code) <> ''",
            name=op.f("ck_allergens_code_canonical"),
        ),
        sa.CheckConstraint(
            "btrim(display_name) <> ''",
            name=op.f("ck_allergens_display_name_not_blank"),
        ),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_allergens")),
        sa.UniqueConstraint("display_name", name="uq_allergens_display_name"),
    )

    # 2. restaurants
    op.create_table(
        "restaurants",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("city", sa.String(length=80), nullable=False),
        sa.Column("cuisine", sa.String(length=80), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("lat", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("lng", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("rating", sa.Numeric(precision=2, scale=1), nullable=False),
        sa.Column("open_time", sa.Time(), nullable=False),
        sa.Column("close_time", sa.Time(), nullable=False),
        sa.Column("is_open", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("price_band", sa.SmallInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_restaurants_name_not_blank")),
        sa.CheckConstraint("btrim(city) <> ''", name=op.f("ck_restaurants_city_not_blank")),
        sa.CheckConstraint(
            "btrim(cuisine) <> ''", name=op.f("ck_restaurants_cuisine_not_blank")
        ),
        sa.CheckConstraint("lat BETWEEN -90 AND 90", name=op.f("ck_restaurants_lat_range")),
        sa.CheckConstraint("lng BETWEEN -180 AND 180", name=op.f("ck_restaurants_lng_range")),
        sa.CheckConstraint("rating BETWEEN 0.0 AND 5.0", name=op.f("ck_restaurants_rating_range")),
        sa.CheckConstraint(
            "open_time <> close_time", name=op.f("ck_restaurants_open_close_distinct")
        ),
        sa.CheckConstraint(
            "price_band BETWEEN 1 AND 4", name=op.f("ck_restaurants_price_band_range")
        ),
        sa.CheckConstraint("updated_at >= created_at", name=op.f("ck_restaurants_timestamps")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restaurants")),
    )
    op.create_index(
        "idx_restaurants_city_cuisine_open",
        "restaurants",
        ["city", "cuisine", "is_open"],
        unique=False,
        postgresql_where=sa.text("is_active = true"),
    )
    op.create_index(
        "idx_restaurants_city_rating",
        "restaurants",
        ["city", sa.text("rating DESC")],
        unique=False,
        postgresql_where=sa.text("is_active = true AND is_open = true"),
    )

    # 3. dishes
    op.create_table(
        "dishes",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("veg_type", sa.String(length=16), nullable=False),
        sa.Column(
            "jain_friendly", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("spice_level", sa.SmallInteger(), nullable=False),
        sa.Column("price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("prep_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("rating", sa.Numeric(precision=2, scale=1), nullable=False),
        sa.Column(
            "is_available", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_dishes_name_not_blank")),
        sa.CheckConstraint(
            "veg_type IN ('veg', 'egg', 'nonveg')", name=op.f("ck_dishes_veg_type_valid")
        ),
        sa.CheckConstraint(
            "NOT jain_friendly OR veg_type = 'veg'", name=op.f("ck_dishes_jain_implies_veg")
        ),
        sa.CheckConstraint(
            "spice_level BETWEEN 0 AND 5", name=op.f("ck_dishes_spice_level_range")
        ),
        sa.CheckConstraint("price > 0", name=op.f("ck_dishes_price_positive")),
        sa.CheckConstraint(
            "prep_minutes > 0", name=op.f("ck_dishes_prep_minutes_positive")
        ),
        sa.CheckConstraint("rating BETWEEN 0.0 AND 5.0", name=op.f("ck_dishes_rating_range")),
        sa.CheckConstraint("updated_at >= created_at", name=op.f("ck_dishes_timestamps")),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name=op.f("fk_dishes_restaurant_id_restaurants"),
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dishes")),
        sa.UniqueConstraint("id", "restaurant_id", name="uq_dishes_id_restaurant"),
    )
    op.create_index("idx_dishes_restaurant_id", "dishes", ["restaurant_id"], unique=False)
    op.create_index(
        "idx_dishes_restaurant_diet_price",
        "dishes",
        ["restaurant_id", "veg_type", "jain_friendly", "price"],
        unique=False,
        postgresql_where=sa.text("is_available = true"),
    )
    op.create_index(
        "idx_dishes_price_prep",
        "dishes",
        ["price", "prep_minutes"],
        unique=False,
        postgresql_where=sa.text("is_available = true"),
    )

    # 4. dish_allergens
    op.create_table(
        "dish_allergens",
        sa.Column("dish_id", sa.String(length=16), nullable=False),
        sa.Column("allergen_code", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["allergen_code"],
            ["allergens.code"],
            name=op.f("fk_dish_allergens_allergen_code_allergens"),
            onupdate="CASCADE",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"],
            ["dishes.id"],
            name=op.f("fk_dish_allergens_dish_id_dishes"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dish_id", "allergen_code", name=op.f("pk_dish_allergens")),
    )
    op.create_index(
        "idx_dish_allergens_allergen_dish",
        "dish_allergens",
        ["allergen_code", "dish_id"],
        unique=False,
    )

    # 5. users
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column(
            "role",
            sa.String(length=24),
            server_default=sa.text("'customer'"),
            nullable=False,
        ),
        sa.Column(
            "is_eval_user", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('customer', 'eval_user', 'admin')",
            name=op.f("ck_users_role_valid"),
        ),
        sa.CheckConstraint(
            "is_eval_user = true OR (email IS NOT NULL AND password_hash IS NOT NULL)",
            name=op.f("ck_users_registered_credentials"),
        ),
        sa.CheckConstraint(
            "NOT is_eval_user OR role = 'eval_user'", name=op.f("ck_users_eval_role")
        ),
        sa.CheckConstraint("updated_at >= created_at", name=op.f("ck_users_timestamps")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("idx_users_active_role", "users", ["is_active", "role"], unique=False)

    # 6. user_profiles
    op.create_table(
        "user_profiles",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "diet",
            sa.String(length=16),
            server_default=sa.text("'nonveg'"),
            nullable=False,
        ),
        sa.Column("city", sa.String(length=80), nullable=False),
        sa.Column("budget", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("delivery_address", sa.Text(), nullable=True),
        sa.Column("delivery_lat", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("delivery_lng", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "diet IN ('veg', 'jain', 'eggetarian', 'nonveg')",
            name=op.f("ck_user_profiles_diet_valid"),
        ),
        sa.CheckConstraint(
            "btrim(city) <> ''", name=op.f("ck_user_profiles_city_not_blank")
        ),
        sa.CheckConstraint(
            "budget IS NULL OR budget > 0", name=op.f("ck_user_profiles_budget_positive")
        ),
        sa.CheckConstraint(
            "delivery_lat IS NULL OR delivery_lat BETWEEN -90 AND 90",
            name=op.f("ck_user_profiles_delivery_lat_range"),
        ),
        sa.CheckConstraint(
            "delivery_lng IS NULL OR delivery_lng BETWEEN -180 AND 180",
            name=op.f("ck_user_profiles_delivery_lng_range"),
        ),
        sa.CheckConstraint(
            "(delivery_lat IS NULL) = (delivery_lng IS NULL)",
            name=op.f("ck_user_profiles_coords_pair"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_profiles_user_id_users"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_profiles")),
    )

    # 7. user_profile_allergens
    op.create_table(
        "user_profile_allergens",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("allergen_code", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["allergen_code"],
            ["allergens.code"],
            name=op.f("fk_user_profile_allergens_allergen_code_allergens"),
            onupdate="CASCADE",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user_profiles.user_id"],
            name=op.f("fk_user_profile_allergens_user_id_user_profiles"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "user_id", "allergen_code", name=op.f("pk_user_profile_allergens")
        ),
    )

    # 8. auth_tokens
    op.create_table(
        "auth_tokens",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column(
            "token_scope",
            sa.String(length=32),
            server_default=sa.text("'api'"),
            nullable=False,
        ),
        sa.Column("label", sa.String(length=80), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_auth_tokens_token_hash_hex")
        ),
        sa.CheckConstraint(
            "token_scope IN ('api', 'eval', 'mcp')", name=op.f("ck_auth_tokens_scope_valid")
        ),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_auth_tokens_expiry")),
        sa.CheckConstraint(
            "revoked_at IS NULL OR revoked_at >= created_at",
            name=op.f("ck_auth_tokens_revoked"),
        ),
        sa.CheckConstraint(
            "last_used_at IS NULL OR last_used_at >= created_at",
            name=op.f("ck_auth_tokens_last_used"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_auth_tokens_user_id_users"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_tokens")),
        sa.UniqueConstraint("token_hash", name="uq_auth_tokens_hash"),
    )
    op.create_index(
        "idx_auth_tokens_user_active",
        "auth_tokens",
        ["user_id", "expires_at"],
        unique=False,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    # 9. carts
    op.create_table(
        "carts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=True),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active', 'checked_out', 'abandoned')",
            name=op.f("ck_carts_status_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_carts_version_positive")),
        sa.CheckConstraint("updated_at >= created_at", name=op.f("ck_carts_timestamps")),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name=op.f("fk_carts_restaurant_id_restaurants"),
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_carts_user_id_users"),
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_carts")),
        sa.UniqueConstraint("id", "restaurant_id", name="uq_carts_id_restaurant"),
        sa.UniqueConstraint(
            "id", "user_id", "restaurant_id", name="uq_carts_id_user_restaurant"
        ),
    )
    op.create_index(
        "uq_carts_one_active_per_user",
        "carts",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "idx_carts_user_created",
        "carts",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )

    # 10. cart_items
    op.create_table(
        "cart_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("dish_id", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity > 0 AND quantity <= 100", name=op.f("ck_cart_items_quantity_range")
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_cart_items_timestamps")
        ),
        sa.ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            ["carts.id", "carts.restaurant_id"],
            name="fk_cart_items_cart_restaurant",
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dish_id", "restaurant_id"],
            ["dishes.id", "dishes.restaurant_id"],
            name="fk_cart_items_dish_restaurant",
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cart_items")),
        sa.UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_dish"),
    )
    op.create_index("idx_cart_items_dish_id", "cart_items", ["dish_id"], unique=False)

    # 11. order_previews
    op.create_table(
        "order_previews",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("cart_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("items_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column(
            "delivery_fee",
            sa.Numeric(precision=10, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "tax_amount",
            sa.Numeric(precision=10, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("eta_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("delivery_address_snapshot", sa.Text(), nullable=True),
        sa.Column(
            "requires_high_value_confirm",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_order_previews_token_hash_hex")
        ),
        sa.CheckConstraint(
            "cart_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_order_previews_cart_hash_hex")
        ),
        sa.CheckConstraint(
            "cart_version >= 1", name=op.f("ck_order_previews_cart_version_positive")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(items_snapshot) = 'array'",
            name=op.f("ck_order_previews_items_snapshot_array"),
        ),
        sa.CheckConstraint("subtotal > 0", name=op.f("ck_order_previews_subtotal_positive")),
        sa.CheckConstraint(
            "delivery_fee >= 0", name=op.f("ck_order_previews_delivery_fee_non_negative")
        ),
        sa.CheckConstraint(
            "tax_amount >= 0", name=op.f("ck_order_previews_tax_amount_non_negative")
        ),
        sa.CheckConstraint(
            "total_amount = subtotal + delivery_fee + tax_amount",
            name=op.f("ck_order_previews_total_arithmetic"),
        ),
        sa.CheckConstraint("eta_minutes > 0", name=op.f("ck_order_previews_eta_positive")),
        sa.CheckConstraint(
            "requires_high_value_confirm = (total_amount > 2000)",
            name=op.f("ck_order_previews_high_value_flag"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_order_previews_expiry")
        ),
        sa.CheckConstraint(
            "consumed_at IS NULL OR consumed_at >= created_at",
            name=op.f("ck_order_previews_consumed"),
        ),
        sa.ForeignKeyConstraint(
            ["cart_id", "user_id", "restaurant_id"],
            ["carts.id", "carts.user_id", "carts.restaurant_id"],
            name="fk_order_previews_cart_user_rest",
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_previews")),
        sa.UniqueConstraint("token_hash", name="uq_order_previews_token_hash"),
        sa.UniqueConstraint(
            "id", "user_id", "restaurant_id", name="uq_order_previews_id_user_rest"
        ),
        sa.UniqueConstraint(
            "id",
            "user_id",
            "cart_id",
            "restaurant_id",
            name="uq_order_previews_id_user_cart_rest",
        ),
    )
    op.create_index(
        "idx_order_previews_cart_active",
        "order_previews",
        ["cart_id", "expires_at"],
        unique=False,
        postgresql_where=sa.text("consumed_at IS NULL"),
    )
    op.create_index(
        "idx_order_previews_expires_at",
        "order_previews",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("consumed_at IS NULL"),
    )

    # 12. orders
    op.create_table(
        "orders",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("source_cart_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("preview_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'confirmed'"),
            nullable=False,
        ),
        sa.Column("subtotal", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column(
            "delivery_fee",
            sa.Numeric(precision=10, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "tax_amount",
            sa.Numeric(precision=10, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("delivery_address_snapshot", sa.Text(), nullable=True),
        sa.Column("eta_minutes_snapshot", sa.SmallInteger(), nullable=False),
        sa.Column(
            "high_value_confirmed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("high_value_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('confirmed', 'preparing', 'out_for_delivery', 'delivered', 'cancelled')",
            name=op.f("ck_orders_status_valid"),
        ),
        sa.CheckConstraint("subtotal > 0", name=op.f("ck_orders_subtotal_positive")),
        sa.CheckConstraint(
            "delivery_fee >= 0", name=op.f("ck_orders_delivery_fee_non_negative")
        ),
        sa.CheckConstraint(
            "tax_amount >= 0", name=op.f("ck_orders_tax_amount_non_negative")
        ),
        sa.CheckConstraint(
            "total_amount = subtotal + delivery_fee + tax_amount",
            name=op.f("ck_orders_total_arithmetic"),
        ),
        sa.CheckConstraint(
            "eta_minutes_snapshot > 0", name=op.f("ck_orders_eta_positive")
        ),
        sa.CheckConstraint(
            "total_amount <= 2000 OR high_value_confirmed = true",
            name=op.f("ck_orders_high_value_confirm"),
        ),
        sa.CheckConstraint(
            "high_value_confirmed = false OR high_value_confirmed_at IS NOT NULL",
            name=op.f("ck_orders_high_value_timestamp"),
        ),
        sa.CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) "
            "OR (status <> 'cancelled' AND cancelled_at IS NULL)",
            name=op.f("ck_orders_cancelled_state"),
        ),
        sa.CheckConstraint(
            "status = 'cancelled' OR cancellation_reason IS NULL",
            name=op.f("ck_orders_cancellation_reason_state"),
        ),
        sa.CheckConstraint("updated_at >= created_at", name=op.f("ck_orders_timestamps")),
        sa.CheckConstraint(
            "cancelled_at IS NULL OR cancelled_at >= created_at",
            name=op.f("ck_orders_cancelled_time"),
        ),
        sa.CheckConstraint(
            "high_value_confirmed_at IS NULL OR high_value_confirmed_at >= created_at",
            name=op.f("ck_orders_high_value_confirmed_time"),
        ),
        sa.ForeignKeyConstraint(
            ["preview_id", "user_id", "restaurant_id"],
            [
                "order_previews.id",
                "order_previews.user_id",
                "order_previews.restaurant_id",
            ],
            name="fk_orders_preview_user_rest",
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["preview_id", "user_id", "source_cart_id", "restaurant_id"],
            [
                "order_previews.id",
                "order_previews.user_id",
                "order_previews.cart_id",
                "order_previews.restaurant_id",
            ],
            name="fk_orders_preview_full",
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_orders")),
        sa.UniqueConstraint("source_cart_id", name="uq_orders_source_cart"),
        sa.UniqueConstraint("preview_id", name="uq_orders_preview_id"),
    )
    op.create_index(
        "idx_orders_user_created",
        "orders",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "idx_orders_restaurant_status",
        "orders",
        ["restaurant_id", "status", sa.text("created_at DESC")],
        unique=False,
    )

    # 13. order_items
    op.create_table(
        "order_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.String(length=16), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("dish_name_snapshot", sa.String(length=160), nullable=False),
        sa.Column("unit_price_snapshot", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("line_total_snapshot", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("veg_type_snapshot", sa.String(length=16), nullable=False),
        sa.Column("jain_friendly_snapshot", sa.Boolean(), nullable=False),
        sa.Column(
            "allergens_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity > 0 AND quantity <= 100", name=op.f("ck_order_items_quantity_range")
        ),
        sa.CheckConstraint(
            "unit_price_snapshot > 0", name=op.f("ck_order_items_unit_price_positive")
        ),
        sa.CheckConstraint(
            "line_total_snapshot = unit_price_snapshot * quantity",
            name=op.f("ck_order_items_line_total_arithmetic"),
        ),
        sa.CheckConstraint(
            "veg_type_snapshot IN ('veg', 'egg', 'nonveg')",
            name=op.f("ck_order_items_veg_type_valid"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(allergens_snapshot) = 'array'",
            name=op.f("ck_order_items_allergens_array"),
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"],
            ["dishes.id"],
            name=op.f("fk_order_items_dish_id_dishes"),
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_order_items_order_id_orders"),
            onupdate="NO ACTION",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_items")),
    )
    op.create_index("idx_order_items_order_id", "order_items", ["order_id"], unique=False)
    op.create_index(
        "idx_order_items_dish_id",
        "order_items",
        ["dish_id"],
        unique=False,
        postgresql_where=sa.text("dish_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("idx_order_items_dish_id", table_name="order_items")
    op.drop_index("idx_order_items_order_id", table_name="order_items")
    op.drop_table("order_items")

    op.drop_index("idx_orders_restaurant_status", table_name="orders")
    op.drop_index("idx_orders_user_created", table_name="orders")
    op.drop_table("orders")

    op.drop_index("idx_order_previews_expires_at", table_name="order_previews")
    op.drop_index("idx_order_previews_cart_active", table_name="order_previews")
    op.drop_table("order_previews")

    op.drop_index("idx_cart_items_dish_id", table_name="cart_items")
    op.drop_table("cart_items")

    op.drop_index("idx_carts_user_created", table_name="carts")
    op.drop_index("uq_carts_one_active_per_user", table_name="carts")
    op.drop_table("carts")

    op.drop_index("idx_auth_tokens_user_active", table_name="auth_tokens")
    op.drop_table("auth_tokens")

    op.drop_table("user_profile_allergens")
    op.drop_table("user_profiles")

    op.drop_index("idx_users_active_role", table_name="users")
    op.drop_table("users")

    op.drop_index("idx_dish_allergens_allergen_dish", table_name="dish_allergens")
    op.drop_table("dish_allergens")

    op.drop_index("idx_dishes_price_prep", table_name="dishes")
    op.drop_index("idx_dishes_restaurant_diet_price", table_name="dishes")
    op.drop_index("idx_dishes_restaurant_id", table_name="dishes")
    op.drop_table("dishes")

    op.drop_index("idx_restaurants_city_rating", table_name="restaurants")
    op.drop_index("idx_restaurants_city_cuisine_open", table_name="restaurants")
    op.drop_table("restaurants")

    op.drop_table("allergens")
