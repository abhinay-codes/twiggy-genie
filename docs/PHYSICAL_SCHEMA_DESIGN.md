# Twiggy Genie – Physical PostgreSQL Schema Design

**Status:** Phase 2.4 – Design Only. No SQLAlchemy models, Alembic migrations, PostgreSQL tables, DDL executions, APIs, services, or repositories have been implemented.

**Target Engine:** PostgreSQL 14+ (uses built-in `gen_random_uuid()` available in PostgreSQL 13+ core without extensions).

**Companion Documents:**
- [DATASET_ANALYSIS.md](DATASET_ANALYSIS.md) (Phase 2.1 – Approved)
- [DATA_DICTIONARY.md](DATA_DICTIONARY.md) (Phase 2.2 – Approved)
- [ER_DIAGRAM.md](ER_DIAGRAM.md) (Phase 2.3 – Approved; updated with Phase 2.4 alignment note)
- [ARCHITECTURE.md](ARCHITECTURE.md) & [API.md](API.md)

---

## 1. Design Overview

This specification translates the approved conceptual ER model into an implementation-ready physical PostgreSQL schema supporting:

1. **Seed catalog preservation:** Exact original string IDs (`R001`–`R120`, `D0001`–`D3000`), duplicate dish names, `spice_level = 0`, overnight opening hours (`18:00-02:00`), authoritative `is_open` override, and verbatim untrusted `description` storage.
2. **Allergen & dietary safety:** Independent `veg_type`, `jain_friendly`, and normalized allergen join tables with strict foreign-key vocabulary enforcement and immutable purchase-time snapshots.
3. **Secure authentication & `/api/eval/token` support:** User accounts decoupled from dietary profiles, plus hashed opaque bearer-token storage with expiry and revocation.
4. **Integrity-hardened carts & checkouts:** Single active cart per user, single-restaurant carts, composite foreign keys guaranteeing dish-to-cart restaurant consistency at the database level, and a dedicated `order_previews` table preventing tampering, staleness, and replay.
5. **Immutable order history & safety auditability:** Full purchase-time snapshots, server-enforced high-value confirmation (`> ₹2,000`), and deterministic status/cancellation lifecycle rules.
6. **Separation of evaluation artifacts:** `dataset/raw/intents.json` remains **outside** PostgreSQL commerce tables.

### Proposed Material Revisions from Phase 2.3

| # | Phase 2.3 Conceptual Model | Phase 2.4 Physical Revision | Rationale |
| --- | --- | --- | --- |
| 1 | `allergens` as `json` on `DISH` and `USER_PROFILE` | Normalized `allergens`, `dish_allergens`, and `user_profile_allergens` tables (`JSONB` retained only on `order_items.allergens_snapshot`) | Eliminates typoed allergen slugs via FK, enables clean indexed `NOT EXISTS` exclusion queries, while keeping order receipts immutable. |
| 2 | Inline preview columns on `CART` | Dedicated `order_previews` table (`orders.preview_id UNIQUE`) | Supports hashed preview tokens, expiry, `cart_version`/`cart_hash` staleness checks, atomic one-time consumption, and multi-preview audit history. |
| 3 | Not modeled in Phase 2.3 | `auth_tokens` table (hashed bearer tokens) | Enables secure issuance, expiry, and revocation for both user logins and `/api/eval/token`. |
| 4 | Single-column FKs on `CART_ITEM` | Composite FKs `(dish_id, restaurant_id)` and `(cart_id, restaurant_id)` + `carts.version` | Prevents cross-restaurant items and items inside empty carts at the database layer; tracks cart mutations against previews. |
| 5 | `USER.email` / `password_hash` implicitly required | Nullable `email` / `password_hash` gated by `is_eval_user` flag | Supports `/api/eval/token` profile-only requests without inventing dummy emails or passwords. |

---

## 2. Table Inventory

Total proposed transactional tables: **13** (`intents.json` excluded by design).

| Domain | Table | Primary Key | Purpose |
| --- | --- | --- | --- |
| Catalog | `restaurants` | `id VARCHAR(16)` | Seeded restaurant master data (`R001`–`R120`). |
| Catalog | `dishes` | `id VARCHAR(16)` | Seeded menu items (`D0001`–`D3000`) owned by restaurants. |
| Catalog | `allergens` | `code VARCHAR(32)` | Canonical allergen lookup vocabulary (`7` seeded codes). |
| Catalog | `dish_allergens` | `(dish_id, allergen_code)` | Many-to-many mapping of allergens present in each dish. |
| Users & Auth | `users` | `id UUID` | Account identity supporting both registered and eval users. |
| Users & Auth | `user_profiles` | `user_id UUID` | User dietary, city, budget, and delivery-location preferences. |
| Users & Auth | `user_profile_allergens` | `(user_id, allergen_code)` | Many-to-many mapping of each user's excluded allergens. |
| Users & Auth | `auth_tokens` | `id UUID` | Hashed bearer tokens with expiry and revocation metadata. |
| Cart | `carts` | `id UUID` | User shopping carts (historical retained; max `1` active per user). |
| Cart | `cart_items` | `id UUID` | Dish line items scoped to a single restaurant's cart. |
| Checkout | `order_previews` | `id UUID` | Server-issued, hashed, expiring, single-use checkout previews. |
| Orders | `orders` | `id UUID` | Confirmed and historical orders with totals, ETA, and audit state. |
| Orders | `order_items` | `id UUID` | Immutable purchase-time snapshots of ordered dishes. |

---

## 3. Detailed Table-by-Table Column Specification

> **Common conventions:**
> - All timestamp columns use `TIMESTAMPTZ` (UTC-aware).
> - All status/enum columns use `VARCHAR` + `CHECK` constraints rather than native PostgreSQL `ENUM` types (see Section 5).
> - All financial amounts use `NUMERIC(10, 2)` in INR.
> - `ON UPDATE` defaults to `NO ACTION` unless explicitly noted (IDs are immutable).

---

### 3.1 `restaurants`

**Purpose:** Master catalog table storing seeded restaurants (preserving `R001`–`R120` verbatim).

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `VARCHAR(16)` | `NOT NULL` | — | **PK** (`pk_restaurants`). Seed IDs `R001`–`R120`; immutable. |
| `name` | `VARCHAR(160)` | `NOT NULL` | — | `CHECK (btrim(name) <> '')`. Non-unique (future-safe). |
| `city` | `VARCHAR(80)` | `NOT NULL` | — | `CHECK (btrim(city) <> '')`. |
| `cuisine` | `VARCHAR(80)` | `NOT NULL` | — | `CHECK (btrim(cuisine) <> '')`. |
| `description` | `TEXT` | `NOT NULL` | `''` | Stored verbatim (including 8 prompt-injection strings for eval fidelity). |
| `lat` | `NUMERIC(9,6)` | `NOT NULL` | — | `CHECK (lat BETWEEN -90 AND 90)`. |
| `lng` | `NUMERIC(9,6)` | `NOT NULL` | — | `CHECK (lng BETWEEN -180 AND 180)`. |
| `rating` | `NUMERIC(2,1)` | `NOT NULL` | — | `CHECK (rating BETWEEN 0.0 AND 5.0)`. |
| `open_time` | `TIME` | `NOT NULL` | — | Opening local time (`Asia/Kolkata`). |
| `close_time` | `TIME` | `NOT NULL` | — | Closing local time (`Asia/Kolkata`). `CHECK (open_time <> close_time)`. |
| `is_open` | `BOOLEAN` | `NOT NULL` | `true` | Authoritative manual availability override (independent of `open_time`/`close_time`). |
| `price_band` | `SMALLINT` | `NOT NULL` | — | `CHECK (price_band BETWEEN 1 AND 4)`. Observed v1: `1`–`3`; allows `4` per README. |
| `is_active` | `BOOLEAN` | `NOT NULL` | `true` | Soft-deactivation flag for retiring restaurants without violating FKs. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Record creation time. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last modification time. |

- **Table CHECK:** `chk_restaurants_timestamps CHECK (updated_at >= created_at)`.
- **Referential actions:** Referenced by `dishes`, `carts`, `order_previews`, `orders` (all `ON DELETE RESTRICT`, `ON UPDATE NO ACTION`).
- **Indexes:** `idx_restaurants_city_cuisine_open (city, cuisine, is_open) WHERE is_active = true`; `idx_restaurants_city_rating (city, rating DESC) WHERE is_active = true AND is_open = true`.
- **Implementation notes:** Do **not** add `UNIQUE(name)`. Treat `description` strictly as untrusted data when serialized to LLMs or MCP clients.

---

### 3.2 `dishes`

**Purpose:** Menu items offered by restaurants (preserving `D0001`–`D3000` verbatim).

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `VARCHAR(16)` | `NOT NULL` | — | **PK** (`pk_dishes`). Seed IDs `D0001`–`D3000`; immutable. |
| `restaurant_id` | `VARCHAR(16)` | `NOT NULL` | — | **FK** → `restaurants(id)` (`ON DELETE RESTRICT`, `ON UPDATE NO ACTION`). |
| `name` | `VARCHAR(160)` | `NOT NULL` | — | `CHECK (btrim(name) <> '')`. **Non-unique** (`739` duplicate `(restaurant_id, name)` groups exist). |
| `veg_type` | `VARCHAR(16)` | `NOT NULL` | — | `CHECK (veg_type IN ('veg', 'egg', 'nonveg'))`. |
| `jain_friendly` | `BOOLEAN` | `NOT NULL` | `false` | `CHECK (NOT jain_friendly OR veg_type = 'veg')`. Does **not** imply allergen-free. |
| `spice_level` | `SMALLINT` | `NOT NULL` | — | `CHECK (spice_level BETWEEN 0 AND 5)`. Matches observed `0`–`5` (`430` dishes have `0`). |
| `price` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (price > 0)`. Unit price in INR. |
| `prep_minutes` | `SMALLINT` | `NOT NULL` | — | `CHECK (prep_minutes > 0)`. Used with travel time for ETA. |
| `rating` | `NUMERIC(2,1)` | `NOT NULL` | — | `CHECK (rating BETWEEN 0.0 AND 5.0)`. |
| `is_available` | `BOOLEAN` | `NOT NULL` | `true` | Item-level availability toggle (supports temporary stockouts without closing restaurant). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Record creation time. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last modification time. |

- **Table CHECK:** `chk_dishes_timestamps CHECK (updated_at >= created_at)`.
- **Unique constraints:** `uq_dishes_id_restaurant UNIQUE (id, restaurant_id)` — **required** to support the composite FK from `cart_items`. **Explicitly NO `UNIQUE (restaurant_id, name)`.**
- **Indexes:**
  - `idx_dishes_restaurant_id (restaurant_id)` (menu retrieval, FK lookups).
  - `idx_dishes_restaurant_diet_price (restaurant_id, veg_type, jain_friendly, price) WHERE is_available = true` (filtered menu queries).
  - `idx_dishes_price_prep (price, prep_minutes) WHERE is_available = true` (budget & ETA discovery).
- **Implementation notes:** Do **not** constrain dish count per restaurant to `25`.

---

### 3.3 `allergens`

**Purpose:** Canonical reference table for tracked food allergens (prevents typoed values across catalog and user profiles).

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `code` | `VARCHAR(32)` | `NOT NULL` | — | **PK** (`pk_allergens`). `CHECK (code = lower(code) AND btrim(code) <> '')`. |
| `display_name` | `VARCHAR(64)` | `NOT NULL` | — | `UNIQUE` (`uq_allergens_display_name`). `CHECK (btrim(display_name) <> '')`. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Record creation time. |

- **Seeded values from v1 dataset (`7` rows):** `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`.
- **Referential actions:** Referenced by `dish_allergens` and `user_profile_allergens` (`ON DELETE RESTRICT`, `ON UPDATE CASCADE`).
- **Indexes:** Primary-key B-tree on `code` suffices (tiny lookup table).

---

### 3.4 `dish_allergens`

**Purpose:** Normalized join table declaring which allergens each dish contains.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `dish_id` | `VARCHAR(16)` | `NOT NULL` | — | **PK (part 1)**, **FK** → `dishes(id)` (`ON DELETE CASCADE`, `ON UPDATE NO ACTION`). |
| `allergen_code` | `VARCHAR(32)` | `NOT NULL` | — | **PK (part 2)**, **FK** → `allergens(code)` (`ON DELETE RESTRICT`, `ON UPDATE CASCADE`). |

- **Unique constraints:** Composite PK `(dish_id, allergen_code)` prevents duplicate allergen tags per dish.
- **Indexes:** `idx_dish_allergens_allergen_dish (allergen_code, dish_id)` (supports fast `NOT EXISTS` allergen-exclusion queries and allergen analytics).
- **Implementation notes:** Absence of rows for a `dish_id` means none of the tracked allergens are listed (`875` seed dishes have `0` rows). `ON DELETE CASCADE` on `dish_id` is safe here because this is a dependent tag table, not order history.

---

### 3.5 `users`

**Purpose:** Account identity for both registered users and ephemeral/evaluation users issued via `/api/eval/token`.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_users`). |
| `email` | `VARCHAR(255)` | `NULL` | `NULL` | `UNIQUE` (`uq_users_email`; multiple `NULL`s allowed in PG). Stored lowercase/trimmed via service. |
| `password_hash` | `TEXT` | `NULL` | `NULL` | Argon2id/bcrypt hash for registered users; `NULL` for eval users. |
| `role` | `VARCHAR(24)` | `NOT NULL` | `'customer'` | `CHECK (role IN ('customer', 'eval_user', 'admin'))`. |
| `is_eval_user` | `BOOLEAN` | `NOT NULL` | `false` | True for accounts provisioned through `/api/eval/token`. |
| `is_active` | `BOOLEAN` | `NOT NULL` | `true` | Account disable/soft-delete flag. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Record creation time. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last modification time. |

- **Table CHECK:**
  - `chk_users_registered_credentials CHECK (is_eval_user = true OR (email IS NOT NULL AND password_hash IS NOT NULL))`.
  - `chk_users_eval_role CHECK (NOT is_eval_user OR role = 'eval_user')` (prevents an eval account from carrying `customer`/`admin` privileges).
- **Table Timestamp CHECK:** `chk_users_timestamps CHECK (updated_at >= created_at)`.
- **Referential actions:** Referenced by `user_profiles`, `auth_tokens`, `carts`, `order_previews`, `orders` (`ON DELETE RESTRICT` on `carts`/`order_previews`/`orders`; `ON DELETE CASCADE` on `user_profiles`/`auth_tokens` only if hard-deleting an unused account).
- **Indexes:** Unique index on `email` (`uq_users_email`); `idx_users_active_role (is_active, role)` (only useful if admin user listing is added — optional/defer until needed).
- **Implementation notes:** Never store plaintext passwords.

---

### 3.6 `user_profiles`

**Purpose:** Stores each user's dietary preferences, city, optional budget cap, and delivery location (decoupled from auth credentials).

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `user_id` | `UUID` | `NOT NULL` | — | **PK** (`pk_user_profiles`), **FK** → `users(id)` (`ON DELETE CASCADE`, `ON UPDATE NO ACTION`). |
| `diet` | `VARCHAR(16)` | `NOT NULL` | `'nonveg'` | `CHECK (diet IN ('veg', 'jain', 'eggetarian', 'nonveg'))`. Exact `/api/eval/token` vocabulary. |
| `city` | `VARCHAR(80)` | `NOT NULL` | — | `CHECK (btrim(city) <> '')`. Matches `restaurants.city` vocabulary. |
| `budget` | `NUMERIC(10,2)` | `NULL` | `NULL` | `CHECK (budget IS NULL OR budget > 0)`. `NULL` = unlimited/no budget cap; `0` is **invalid**. |
| `delivery_address` | `TEXT` | `NULL` | `NULL` | Optional default delivery address (nullable for `/api/eval/token` profiles). |
| `delivery_lat` | `NUMERIC(9,6)` | `NULL` | `NULL` | `CHECK (delivery_lat IS NULL OR delivery_lat BETWEEN -90 AND 90)`. |
| `delivery_lng` | `NUMERIC(9,6)` | `NULL` | `NULL` | `CHECK (delivery_lng IS NULL OR delivery_lng BETWEEN -180 AND 180)`. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last preference update time. |

- **Table CHECK:** `chk_user_profiles_coords_pair CHECK ((delivery_lat IS NULL) = (delivery_lng IS NULL))` (both coordinates present or both `NULL`).
- **Indexes:** PK on `user_id` covers all direct lookups.
- **Dietary Mapping Contract (API/Profile → `dishes`):** `dishes.veg_type` stays unchanged (`'veg'`, `'egg'`, `'nonveg'`). Services translate `user_profiles.diet` as follows:

  | `user_profiles.diet` | Allowed `dishes` filter | Notes |
  | --- | --- | --- |
  | `veg` | `veg_type = 'veg'` | Excludes `egg` and `nonveg`. |
  | `jain` | `veg_type = 'veg' AND jain_friendly = true` | Allergen exclusions remain independent (`443/768` Jain dishes carry allergens). |
  | `eggetarian` | `veg_type IN ('veg', 'egg')` | Agreed dietary interpretation allowing vegetarian + egg dishes, excluding `nonveg`. |
  | `nonveg` | No `veg_type` restriction (`'veg'`, `'egg'`, `'nonveg'`) | Allergen exclusions still apply strictly. |

  *Never rename the dataset's `dishes.veg_type = 'egg'` value to `'eggetarian'`.*

---

### 3.7 `user_profile_allergens`

**Purpose:** Normalized list of allergens excluded by a user's profile.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `user_id` | `UUID` | `NOT NULL` | — | **PK (part 1)**, **FK** → `user_profiles(user_id)` (`ON DELETE CASCADE`, `ON UPDATE NO ACTION`). |
| `allergen_code` | `VARCHAR(32)` | `NOT NULL` | — | **PK (part 2)**, **FK** → `allergens(code)` (`ON DELETE RESTRICT`, `ON UPDATE CASCADE`). |

- **Indexes:** PK `(user_id, allergen_code)` covers per-user exclusion lookups.
- **Implementation notes:** Guarantees every profile allergen exists in `allergens`. Empty set = no allergen exclusions.

---

### 3.8 `auth_tokens`

**Purpose:** Stores **hashed** opaque bearer tokens issued on login or via `/api/eval/token`, supporting expiry and instant server-side revocation.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_auth_tokens`). |
| `user_id` | `UUID` | `NOT NULL` | — | **FK** → `users(id)` (`ON DELETE CASCADE`, `ON UPDATE NO ACTION`). |
| `token_hash` | `CHAR(64)` | `NOT NULL` | — | **UNIQUE** (`uq_auth_tokens_hash`). `CHECK (token_hash ~ '^[0-9a-f]{64}$')` (SHA-256 lowercase hex). |
| `token_scope` | `VARCHAR(32)` | `NOT NULL` | `'api'` | `CHECK (token_scope IN ('api', 'eval', 'mcp'))`. |
| `label` | `VARCHAR(80)` | `NULL` | `NULL` | Optional client/eval label for audit logs. |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | — | Token expiry timestamp. |
| `revoked_at` | `TIMESTAMPTZ` | `NULL` | `NULL` | Populated upon logout or forced revocation. |
| `last_used_at` | `TIMESTAMPTZ` | `NULL` | `NULL` | Optional usage timestamp (throttled update). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Token issuance time. |

- **Table CHECKs:**
  - `chk_auth_tokens_expiry CHECK (expires_at > created_at)`
  - `chk_auth_tokens_revoked CHECK (revoked_at IS NULL OR revoked_at >= created_at)`
  - `chk_auth_tokens_last_used CHECK (last_used_at IS NULL OR last_used_at >= created_at)`

- **Indexes:**
  - Unique B-tree on `token_hash` (`uq_auth_tokens_hash`) — O(log n) auth lookup on every request.
  - `idx_auth_tokens_user_active (user_id, expires_at) WHERE revoked_at IS NULL` (revoke-all / session listing).
- **Implementation notes:** **Never store plaintext bearer tokens.** Generate with `secrets.token_urlsafe(32)`, return plaintext once, persist only `sha256(token).hexdigest()`.

---

### 3.9 `carts`

**Purpose:** Tracks a user's active shopping basket (max `1` active per user) and preserves historical `checked_out`/`abandoned` carts.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_carts`). |
| `user_id` | `UUID` | `NOT NULL` | — | **FK** → `users(id)` (`ON DELETE RESTRICT`, `ON UPDATE NO ACTION`). |
| `restaurant_id` | `VARCHAR(16)` | `NULL` | `NULL` | **FK** → `restaurants(id)` (`ON DELETE RESTRICT`, `ON UPDATE NO ACTION`). `NULL` only when empty. |
| `status` | `VARCHAR(24)` | `NOT NULL` | `'active'` | `CHECK (status IN ('active', 'checked_out', 'abandoned'))`. |
| `version` | `INTEGER` | `NOT NULL` | `1` | `CHECK (version >= 1)`. Incremented atomically on every cart-item mutation (invalidates stale previews). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Cart creation time. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last modification time. |

- **Unique constraints:**
  - `uq_carts_id_restaurant UNIQUE (id, restaurant_id)` — enables the composite FK from `cart_items`.
  - `uq_carts_id_user_restaurant UNIQUE (id, user_id, restaurant_id)` — enables the cross-entity ownership & restaurant composite FK from `order_previews`.
  - **Partial unique index:** `uq_carts_one_active_per_user UNIQUE (user_id) WHERE status = 'active'` — enforces **at most one active cart per user**.
- **Table CHECK:** `chk_carts_timestamps CHECK (updated_at >= created_at)`.
- **Indexes:**
  - `uq_carts_one_active_per_user` (also serves active-cart retrieval by `user_id`).
  - `idx_carts_user_created (user_id, created_at DESC)` (cart history lookup if needed).
- **Implementation notes:** PostgreSQL treats `NULL` values in `UNIQUE (id, restaurant_id)` as distinct, while `cart_items.restaurant_id` is `NOT NULL` — guaranteeing no item can ever be inserted into a cart whose `restaurant_id` is `NULL`. Clearing the last item resets `restaurant_id = NULL` inside the same transaction.

---

### 3.10 `cart_items`

**Purpose:** Line items inside a cart, referencing canonical `dishes.id` and guaranteeing single-restaurant consistency via composite foreign keys.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_cart_items`). |
| `cart_id` | `UUID` | `NOT NULL` | — | Part of composite FK → `carts(id, restaurant_id)` (`ON DELETE CASCADE`, `ON UPDATE NO ACTION`). |
| `restaurant_id` | `VARCHAR(16)` | `NOT NULL` | — | Part of **both** composite FKs below. Matches parent cart **and** dish restaurant. |
| `dish_id` | `VARCHAR(16)` | `NOT NULL` | — | Part of composite FK → `dishes(id, restaurant_id)` (`ON DELETE RESTRICT`, `ON UPDATE NO ACTION`). |
| `quantity` | `INTEGER` | `NOT NULL` | — | `CHECK (quantity > 0 AND quantity <= 100)`. Design assumption: accommodates bulk orders (e.g., intent `#5`: `10` items) while preventing absurd/overflow quantities. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Added time. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last quantity update time. |

- **Table CHECK:** `chk_cart_items_timestamps CHECK (updated_at >= created_at)`.

- **Unique constraints:** `uq_cart_items_cart_dish UNIQUE (cart_id, dish_id)` (adding an existing dish increments `quantity` instead of creating duplicate rows).
- **Composite Foreign Keys:**
  1. `fk_cart_items_cart_restaurant`: `(cart_id, restaurant_id) REFERENCES carts (id, restaurant_id)` (`ON DELETE CASCADE`).
  2. `fk_cart_items_dish_restaurant`: `(dish_id, restaurant_id) REFERENCES dishes (id, restaurant_id)` (`ON DELETE RESTRICT`).
  - *Guarantee:* It is **mathematically impossible** in PostgreSQL for a cart to contain dishes from two different restaurants, or for an empty cart (`restaurant_id IS NULL`) to hold items.
- **Indexes:** `uq_cart_items_cart_dish (cart_id, dish_id)` serves cart-item listing; `idx_cart_items_dish_id (dish_id)` aids dish availability/reference checks.
- **Implementation notes:** Duplicate dish *names* are allowed because uniqueness is on `dish_id`, never `name`.

---

### 3.11 `order_previews`

**Purpose:** Dedicated table storing server-issued, expiring, single-use checkout previews bound to a specific user, cart, cart version, and price snapshot.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_order_previews`). |
| `token_hash` | `CHAR(64)` | `NOT NULL` | — | **UNIQUE** (`uq_order_previews_token_hash`). `CHECK (token_hash ~ '^[0-9a-f]{64}$')` (SHA-256 lowercase hex). |
| `user_id` | `UUID` | `NOT NULL` | — | Part of composite FK → `carts(id, user_id, restaurant_id)`. |
| `cart_id` | `UUID` | `NOT NULL` | — | Part of composite FK → `carts(id, user_id, restaurant_id)`. |
| `restaurant_id` | `VARCHAR(16)` | `NOT NULL` | — | Part of composite FK → `carts(id, user_id, restaurant_id)`. |
| `cart_version` | `INTEGER` | `NOT NULL` | — | `CHECK (cart_version >= 1)`. Must equal `carts.version` at confirmation time. |
| `cart_hash` | `CHAR(64)` | `NOT NULL` | — | `CHECK (cart_hash ~ '^[0-9a-f]{64}$')`. SHA-256 of canonicalized `(dish_id, quantity, unit_price, sorted_allergens)`. |
| `items_snapshot` | `JSONB` | `NOT NULL` | — | `CHECK (jsonb_typeof(items_snapshot) = 'array')`. Immutable preview line-item snapshot (names, prices, diet, sorted allergens). |
| `subtotal` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (subtotal > 0)`. |
| `delivery_fee` | `NUMERIC(10,2)` | `NOT NULL` | `0.00` | `CHECK (delivery_fee >= 0)`. |
| `tax_amount` | `NUMERIC(10,2)` | `NOT NULL` | `0.00` | `CHECK (tax_amount >= 0)`. |
| `total_amount` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (total_amount = subtotal + delivery_fee + tax_amount)`. |
| `eta_minutes` | `SMALLINT` | `NOT NULL` | — | `CHECK (eta_minutes > 0)`. Parallel-prep interpretation: `max(prep_minutes) + travel_minutes` (see Section 8). |
| `delivery_address_snapshot` | `TEXT` | `NULL` | `NULL` | Address bound when preview was generated. |
| `requires_high_value_confirm` | `BOOLEAN` | `NOT NULL` | `false` | `CHECK (requires_high_value_confirm = (total_amount > 2000))`. Strictly `> ₹2,000.00` (`₹2,000.00` exact does **not** trigger). |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | — | Short TTL (MVP default: `10` min). |
| `consumed_at` | `TIMESTAMPTZ` | `NULL` | `NULL` | Set atomically during order creation (replay protection; rolls back on failure). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Preview creation time. |

- **Unique Constraints & Composite Foreign Key:**
  - `uq_order_previews_id_user_rest UNIQUE (id, user_id, restaurant_id)` — backs the always-enforced `orders` 3-column FK.
  - `uq_order_previews_id_user_cart_rest UNIQUE (id, user_id, cart_id, restaurant_id)` — backs the `orders` 4-column FK when `source_cart_id IS NOT NULL`.
  - `fk_order_previews_cart_user_rest`: `(cart_id, user_id, restaurant_id) REFERENCES carts (id, user_id, restaurant_id)` (`ON DELETE RESTRICT`). Because all 3 columns are `NOT NULL`, PostgreSQL **unconditionally guarantees** the preview matches the cart's owner and restaurant (and cannot point to an empty `NULL`-restaurant cart).
- **Table CHECKs:**
  - `chk_order_previews_expiry CHECK (expires_at > created_at)`
  - `chk_order_previews_consumed CHECK (consumed_at IS NULL OR consumed_at >= created_at)`
- **Indexes:**
  - Unique B-tree on `token_hash` (`uq_order_previews_token_hash`).
  - `idx_order_previews_cart_active (cart_id, expires_at) WHERE consumed_at IS NULL` (lookup unexpired preview for a cart).
  - `idx_order_previews_expires_at (expires_at) WHERE consumed_at IS NULL` (cleanup/monitoring of expired previews).
- **Implementation notes:** Plaintext preview token is returned **once** to the caller; only `token_hash` is persisted. See Section 8 for the full 11-step atomic confirmation transaction.

---

### 3.12 `orders`

**Purpose:** Authoritative record of placed, active, completed, and cancelled orders with immutable checkout financials, delivery snapshot, and safety confirmation audit fields.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_orders`). |
| `user_id` | `UUID` | `NOT NULL` | — | Part of composite FKs → `order_previews` (always enforced via `fk_orders_preview_user_rest`). |
| `restaurant_id` | `VARCHAR(16)` | `NOT NULL` | — | Part of composite FKs → `order_previews` (always enforced via `fk_orders_preview_user_rest`). |
| `source_cart_id` | `UUID` | `NULL` | `NULL` | **UNIQUE** (`uq_orders_source_cart`, PG allows multiple `NULL`s). Part of composite FK `fk_orders_preview_full` when non-null. |
| `preview_id` | `UUID` | `NOT NULL` | — | **UNIQUE** (`uq_orders_preview_id`). Part of composite FKs → `order_previews`. Guarantees 1:1 preview consumption. |
| `status` | `VARCHAR(32)` | `NOT NULL` | `'confirmed'` | `CHECK (status IN ('confirmed', 'preparing', 'out_for_delivery', 'delivered', 'cancelled'))`. *(Note: preview happens prior to order creation; see Section 11.)* |
| `subtotal` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (subtotal > 0)`. |
| `delivery_fee` | `NUMERIC(10,2)` | `NOT NULL` | `0.00` | `CHECK (delivery_fee >= 0)`. |
| `tax_amount` | `NUMERIC(10,2)` | `NOT NULL` | `0.00` | `CHECK (tax_amount >= 0)`. |
| `total_amount` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (total_amount = subtotal + delivery_fee + tax_amount)`. |
| `delivery_address_snapshot` | `TEXT` | `NULL` | `NULL` | Immutable delivery address snapshot (never overwritten by later profile edits or prompt injections). |
| `eta_minutes_snapshot` | `SMALLINT` | `NOT NULL` | — | `CHECK (eta_minutes_snapshot > 0)`. |
| `high_value_confirmed` | `BOOLEAN` | `NOT NULL` | `false` | `CHECK (total_amount <= 2000 OR high_value_confirmed = true)`. Exact `₹2,000.00` does **not** trigger; `₹2,000.01+` requires `true`. |
| `high_value_confirmed_at` | `TIMESTAMPTZ` | `NULL` | `NULL` | `CHECK (high_value_confirmed = false OR high_value_confirmed_at IS NOT NULL)`. |
| `cancelled_at` | `TIMESTAMPTZ` | `NULL` | `NULL` | `CHECK ((status = 'cancelled' AND cancelled_at IS NOT NULL) OR (status <> 'cancelled' AND cancelled_at IS NULL))`. |
| `cancellation_reason` | `TEXT` | `NULL` | `NULL` | Populated on cancellation (`CHECK (status = 'cancelled' OR cancellation_reason IS NULL)`). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Order placement time. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | `now()` | Last status update time. |

- **Composite Foreign Keys (handling nullable `source_cart_id` safely under PostgreSQL `MATCH SIMPLE`):**
  1. `fk_orders_preview_user_rest`: `(preview_id, user_id, restaurant_id) REFERENCES order_previews (id, user_id, restaurant_id)` (`ON DELETE RESTRICT`). All 3 columns are `NOT NULL`, so this FK **always fires**, even if `source_cart_id IS NULL`. *(Avoids the `MATCH SIMPLE` pitfall where a single 4-column FK with a `NULL` column would skip validation entirely!)*
  2. `fk_orders_preview_full`: `(preview_id, user_id, source_cart_id, restaurant_id) REFERENCES order_previews (id, user_id, cart_id, restaurant_id)` (`ON DELETE RESTRICT`). Enforced whenever `source_cart_id IS NOT NULL`, transitively guaranteeing `source_cart_id` also matches the cart's `user_id` and `restaurant_id` (via `order_previews.fk_order_previews_cart_user_rest`).
- **Table CHECKs:**
  - `chk_orders_timestamps CHECK (updated_at >= created_at)`
  - `chk_orders_cancelled_time CHECK (cancelled_at IS NULL OR cancelled_at >= created_at)`
  - `chk_orders_hv_confirmed_time CHECK (high_value_confirmed_at IS NULL OR high_value_confirmed_at >= created_at)` *(safe because `now()` in the insert transaction sets both `created_at` and `high_value_confirmed_at`; omit if confirming in a separate earlier timestamp column).*
- **Indexes:**
  - `idx_orders_user_created (user_id, created_at DESC)` (user order history pagination).
  - `idx_orders_restaurant_status (restaurant_id, status, created_at DESC)` (restaurant fulfillment dashboard / open order checks).
  - Unique indexes from `source_cart_id` and `preview_id` (double-checkout / replay protection).
- **Implementation notes:** Order tracking by ID uses `pk_orders`. Service layer must always scope `GET` order/history lookups to the authenticated `user_id` (unless `admin`).

---

### 3.13 `order_items`

**Purpose:** Immutable purchase-time line items preserving what the user bought, paid, and what dietary/allergen state applied at checkout.

| Column | PostgreSQL Type | Nullable | Default | Keys / Constraints |
| --- | --- | --- | --- | --- |
| `id` | `UUID` | `NOT NULL` | `gen_random_uuid()` | **PK** (`pk_order_items`). |
| `order_id` | `UUID` | `NOT NULL` | — | **FK** → `orders(id)` (`ON DELETE RESTRICT`, `ON UPDATE NO ACTION`). |
| `dish_id` | `VARCHAR(16)` | `NULL` | `NULL` | **FK** → `dishes(id)` (`ON DELETE RESTRICT` normally; nullable only if future archival detaches catalog rows). |
| `quantity` | `INTEGER` | `NOT NULL` | — | `CHECK (quantity > 0 AND quantity <= 100)`. Matches `cart_items.quantity` bound. |
| `dish_name_snapshot` | `VARCHAR(160)` | `NOT NULL` | — | Exact dish name at purchase time. |
| `unit_price_snapshot` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (unit_price_snapshot > 0)`. |
| `line_total_snapshot` | `NUMERIC(10,2)` | `NOT NULL` | — | `CHECK (line_total_snapshot = unit_price_snapshot * quantity)`. |
| `veg_type_snapshot` | `VARCHAR(16)` | `NOT NULL` | — | `CHECK (veg_type_snapshot IN ('veg', 'egg', 'nonveg'))`. Unchanged dataset vocabulary. |
| `jain_friendly_snapshot` | `BOOLEAN` | `NOT NULL` | — | Exact Jain-friendly flag at purchase time. |
| `allergens_snapshot` | `JSONB` | `NOT NULL` | `'[]'::jsonb` | `CHECK (jsonb_typeof(allergens_snapshot) = 'array')`. Service validates canonical `allergens.code` values, deduplicates, and **sorts alphabetically** before saving (`296` seed dishes are unsorted in raw files). |

- **Indexes:**
  - `idx_order_items_order_id (order_id)` (fetching all line items for an order receipt).
  - `idx_order_items_dish_id (dish_id) WHERE dish_id IS NOT NULL` (popularity/reorder analytics).
- **Implementation notes:** Do **not** join live `dishes` to render historical receipts; always display the `*_snapshot` columns.

---

## 4. Primary-Key Strategy

| Entity Group | Chosen PK Type | Rationale |
| --- | --- | --- |
| Seed catalog (`restaurants`, `dishes`) | `VARCHAR(16)` (natural/external ID) | Preserves `R001`–`R120` and `D0001`–`D3000` verbatim as required by automated challenge tests and MCP contracts. |
| Lookup (`allergens`) | `VARCHAR(32)` (canonical code) | Human-readable, self-documenting FK values (`'peanut'`, `'dairy'`), tiny static set. |
| New transactional entities (`users`, `auth_tokens`, `carts`, `cart_items`, `order_previews`, `orders`, `order_items`) | PostgreSQL `UUID` (`DEFAULT gen_random_uuid()`) | Selected over `BIGINT IDENTITY` (see comparison below). |
| Dependent 1:1 / M:N tables (`user_profiles`, `dish_allergens`, `user_profile_allergens`) | Parent PK / Composite PK | Eliminates redundant surrogate IDs and enforces uniqueness structurally. |

### `UUID` vs. `BIGINT GENERATED ALWAYS AS IDENTITY`

| Criterion | `UUID` (`gen_random_uuid()`) *(Chosen)* | `BIGINT IDENTITY` |
| --- | --- | --- |
| **Security / enumeration** | Non-enumerable; resists IDOR guessing in REST & MCP tool calls | Sequential (`1, 2, 3…`); leaks order volume and invites probing |
| **Storage & index size** | 16 bytes (slightly larger B-tree indexes) | 8 bytes (more compact) |
| **Write locality** | Random v4 causes minor B-tree fragmentation at very high scale (negligible for this workload; UUIDv7 is a future upgrade path) | Strictly append-only, optimal B-tree locality |
| **API & distributed IDs** | Clean JSON string representation; can be pre-generated client/service-side with zero sequence contention | Requires DB round-trip (`RETURNING id`) |
| **Human readability** | Verbose in SQL/logs | Short and easy to read |

---

## 5. Data Type Decisions and Rationale

| Domain Concept | Chosen PG Type | Rationale & Comparison |
| --- | --- | --- |
| Seed IDs | `VARCHAR(16)` | Exact fit for `R001`–`R120`, `D0001`–`D3000`, with room for growth. |
| Names / city / cuisine | `VARCHAR(80–160)` | Bounded sane limits for index efficiency (`CHECK btrim <> ''`). |
| Descriptions / addresses | `TEXT` | Unbounded free text without arbitrary truncation; PG stores identically to `VARCHAR` internally. |
| Latitude / longitude | `NUMERIC(9,6)` | Exact decimal round-trip for observed 3–5 decimal coords with ~0.11 m resolution; cast to `float` only in Haversine ETA math. *(Alternative: PostGIS `geography(Point, 4326)` if spatial radius queries are added later.)* |
| **Ratings** | **`NUMERIC(2,1)`** | **Chosen over `REAL`/`DOUBLE PRECISION`:** `100%` of observed ratings have exactly `1` decimal place (`3.0`–`4.9`). Avoids IEEE-754 drift (e.g., `4.1` stored as `4.0999999`). |
| **Money (prices & totals)** | **`NUMERIC(10,2)`** | **Chosen over `INTEGER`:** Dataset prices are whole INR (`92`–`706`), but future GST (e.g., 5% of `₹277` = `₹13.85`), delivery fees, and discounts require exact base-10 fractional arithmetic. Stores whole rupees losslessly (`343.00`), supports up to `₹99,999,999.99`. Service layer uses Python `Decimal` with **`ROUND_HALF_UP`** to `0.01`. |
| Preparation time | `SMALLINT` | Range `10`–`30` min observed; fits comfortably with `> 0` check. |
| Spice level | `SMALLINT` | Observed `0`–`5` (`430` dishes have `0`, contradicting README's `1–5`). |
| Dietary classification | `VARCHAR(16)` + `CHECK` + `BOOLEAN` | `veg_type IN ('veg','egg','nonveg')` + independent `jain_friendly` (`NOT jain_friendly OR veg_type = 'veg'`). Jain-friendly **never** implies allergen-free (`443/768` contain allergens). |
| Booleans | `BOOLEAN` | Native type; ingestion parses Python CSV literals explicitly if ever reading CSV. |
| **Opening hours** | **`TIME` pair (`open_time`, `close_time`)** | Unambiguously represents overnight windows like `18:00-02:00` (`close_time < open_time`). Evaluation rule in `Asia/Kolkata`: if `close_time > open_time` then `open_time <= t < close_time`; else `t >= open_time OR t < close_time`. **`is_open = false` overrides scheduled hours authoritatively** (all `9` closed seed restaurants still have `10:00-23:00`). |
| JSON snapshots | `JSONB` | Binary indexed format for `order_previews.items_snapshot` and `order_items.allergens_snapshot`. |
| Timestamps | `TIMESTAMPTZ` | Timezone-aware UTC storage; avoids naive-timestamp bugs. |
| Status enums | `VARCHAR` + `CHECK` | Easier to evolve in Alembic migrations than PostgreSQL native `CREATE TYPE ... AS ENUM`. |

### Allergens Comparison (`TEXT[]` vs. `JSONB` vs. Normalized Join Tables)

| Criterion | `TEXT[]` | `JSONB` | Normalized Join Tables *(Chosen for live data)* |
| --- | --- | --- | --- |
| Vocabulary integrity (FK) | None (typos allowed) | None (typos allowed) | **Strict FK** to `allergens(code)` |
| Exclusion query (`NOT contains`) | GIN index + `NOT (allergens @> ARRAY[...])` | GIN index + `NOT (allergens ?| ...)` | Indexed `NOT EXISTS` join on `(allergen_code, dish_id)` |
| Duplicate tags possible? | Yes (needs app logic) | Yes | **Impossible** (composite PK) |
| Readability / schema self-doc | Moderate | Moderate | **Highest** (explicit M:N schema) |
| Historical snapshot stability | Good for receipts | **Best (`JSONB`) for `order_items`** | Bad if coupled to mutable lookup table |

**Decision:** Use **normalized tables** (`allergens`, `dish_allergens`, `user_profile_allergens`) for authoritative catalog and user safety rules, and **`JSONB`** (`allergens_snapshot`) on `order_items` for immutable historical receipts.

---

## 6. Relationships and Referential Actions

| Parent Table | Child Table | Relationship | Key / Constraint | `ON DELETE` | `ON UPDATE` |
| --- | --- | --- | --- | --- | --- |
| `restaurants` | `dishes` | 1 : N | `dishes.restaurant_id → restaurants.id` | `RESTRICT` | `NO ACTION` |
| `dishes` | `dish_allergens` | 1 : N | `dish_allergens.dish_id → dishes.id` | `CASCADE` | `NO ACTION` |
| `allergens` | `dish_allergens` | 1 : N | `dish_allergens.allergen_code → allergens.code` | `RESTRICT` | `CASCADE` |
| `users` | `user_profiles` | 1 : 1 | `user_profiles.user_id → users.id` | `CASCADE` | `NO ACTION` |
| `user_profiles` | `user_profile_allergens` | 1 : N | `user_profile_allergens.user_id → user_profiles.user_id` | `CASCADE` | `NO ACTION` |
| `allergens` | `user_profile_allergens` | 1 : N | `user_profile_allergens.allergen_code → allergens.code` | `RESTRICT` | `CASCADE` |
| `users` | `auth_tokens` | 1 : N | `auth_tokens.user_id → users.id` | `CASCADE` | `NO ACTION` |
| `users` | `carts` | 1 : N (≤1 active) | `carts.user_id → users.id` | `RESTRICT` | `NO ACTION` |
| `restaurants` | `carts` | 0..1 : N | `carts.restaurant_id → restaurants.id` | `RESTRICT` | `NO ACTION` |
| `carts` | `cart_items` | 1 : N | `(cart_id, restaurant_id) → carts(id, restaurant_id)` | `CASCADE` | `NO ACTION` |
| `dishes` | `cart_items` | 1 : N | `(dish_id, restaurant_id) → dishes(id, restaurant_id)` | `RESTRICT` | `NO ACTION` |
| `carts` | `order_previews` | 1 : N | `(cart_id, user_id, restaurant_id) → carts(id, user_id, restaurant_id)` | `RESTRICT` | `NO ACTION` |
| `order_previews` | `orders` | 1 : 1 | `(preview_id, user_id, restaurant_id) → order_previews(id, user_id, restaurant_id)` *(always enforced)* + `(preview_id, user_id, source_cart_id, restaurant_id) → order_previews(id, user_id, cart_id, restaurant_id)` *(enforced when `source_cart_id IS NOT NULL`)* | `RESTRICT` | `NO ACTION` |
| `orders` | `order_items` | 1 : N (≥1) | `order_items.order_id → orders.id` | `RESTRICT` | `NO ACTION` |
| `dishes` | `order_items` | 0..1 : N | `order_items.dish_id → dishes.id` | `RESTRICT` | `NO ACTION` |

*Note on caller ownership:* Composite foreign keys guarantee internal consistency across rows (`carts`, `order_previews`, `orders`). The **service layer must still verify** that the authenticated bearer user (`auth_tokens.user_id`) equals `carts.user_id`, `order_previews.user_id`, or `orders.user_id` on every request. Also, `order_previews` already carries the composite FK to `carts(id, user_id, restaurant_id)`, so `orders` inherits cart-owner/restaurant integrity transitively without duplicating redundant FKs directly to `users`/`restaurants`/`carts`.

---

## 7. Consolidated Constraints & Indexes

### Key Unique Constraints & Partial Unique Indexes
- `uq_dishes_id_restaurant` on `dishes (id, restaurant_id)` — enables composite FK from `cart_items`.
- `uq_allergens_display_name` on `allergens (display_name)` — prevents duplicate labels.
- `uq_users_email` on `users (email)` — prevents duplicate registered emails (multiple `NULL`s allowed for eval users).
- `uq_auth_tokens_hash` on `auth_tokens (token_hash)` — unique token lookup & collision guard.
- `uq_carts_id_restaurant` on `carts (id, restaurant_id)` — enables composite FK from `cart_items`.
- `uq_carts_id_user_restaurant` on `carts (id, user_id, restaurant_id)` — enables cross-entity composite FK from `order_previews`.
- `uq_order_previews_id_user_rest` on `order_previews (id, user_id, restaurant_id)` — enables unconditional 3-column FK from `orders`.
- `uq_order_previews_id_user_cart_rest` on `order_previews (id, user_id, cart_id, restaurant_id)` — enables conditional 4-column FK from `orders` when `source_cart_id IS NOT NULL`.
- `uq_carts_one_active_per_user` (partial unique) on `carts (user_id) WHERE status = 'active'` — at most `1` active cart per user.
- `uq_cart_items_cart_dish` on `cart_items (cart_id, dish_id)` — merges repeat adds by quantity increment.
- `uq_order_previews_token_hash` on `order_previews (token_hash)` — unique preview lookup.
- `uq_orders_source_cart` on `orders (source_cart_id)` — prevents double-checkout of same cart.
- `uq_orders_preview_id` on `orders (preview_id)` — prevents preview replay across orders.

### Key Indexes & Query Mapping

| Index | Columns / Predicate | Supported Query |
| --- | --- | --- |
| `idx_restaurants_city_cuisine_open` | `(city, cuisine, is_open) WHERE is_active = true` | Restaurant search by city, cuisine, availability. |
| `idx_restaurants_city_rating` | `(city, rating DESC) WHERE is_active = true AND is_open = true` | Default sorted discovery of open restaurants in a city. |
| `idx_dishes_restaurant_id` | `(restaurant_id)` | Full menu retrieval (`get_menu("R001")`). |
| `idx_dishes_restaurant_diet_price` | `(restaurant_id, veg_type, jain_friendly, price) WHERE is_available = true` | Menu filtering by diet/Jain/budget. |
| `idx_dishes_price_prep` | `(price, prep_minutes) WHERE is_available = true` | Cross-restaurant dish discovery under price/ETA caps. |
| `idx_dish_allergens_allergen_dish` | `(allergen_code, dish_id)` | Fast `NOT EXISTS` allergen exclusion filtering. |
| `idx_auth_tokens_user_active` | `(user_id, expires_at) WHERE revoked_at IS NULL` | Revoke-all / active-token management. |
| `uq_carts_one_active_per_user` | `(user_id) WHERE status = 'active'` | Active cart retrieval by user. |
| `uq_cart_items_cart_dish` | `(cart_id, dish_id)` | Cart item listing and upsert-by-dish. |
| `idx_cart_items_dish_id` | `(dish_id)` | Checking open carts referencing a dish. |
| `idx_order_previews_cart_active` | `(cart_id, expires_at) WHERE consumed_at IS NULL` | Latest valid preview lookup for a cart. |
| `idx_order_previews_expires_at` | `(expires_at) WHERE consumed_at IS NULL` | Expired preview cleanup jobs. |
| `idx_orders_user_created` | `(user_id, created_at DESC)` | Paginated user order history. |
| `idx_orders_restaurant_status` | `(restaurant_id, status, created_at DESC)` | Restaurant order queue / tracking. |
| `idx_order_items_order_id` | `(order_id)` | Receipt line-item retrieval. |
| `idx_order_items_dish_id` | `(dish_id) WHERE dish_id IS NOT NULL` | Reorder / dish popularity queries. |

*Deferred search index:* Add `pg_trgm` GIN indexes on `restaurants.name` / `dishes.name` only if substring/fuzzy search latency warrants it beyond `120` restaurants / `3,000` dishes.

---

## 8. Cart, Empty-Cart Invariant, Checkout Atomicity & ETA Design

### Cart Consistency Flow & Empty-Cart Invariant
Intended invariants:
1. An **empty** cart has `restaurant_id = NULL`.
2. A **non-empty** cart has a valid `restaurant_id`.
3. Every `cart_items` row belongs to that exact `restaurant_id`.
4. Removing the last `cart_items` row resets `restaurant_id = NULL` (and bumps `version`).
5. Adding the first `cart_items` row assigns `carts.restaurant_id = dish.restaurant_id` (and bumps `version`).

**What PostgreSQL guarantees vs. what the service layer guarantees:**
- **DB-enforced:** Composite FKs (`cart_items.restaurant_id NOT NULL`, `fk_cart_items_cart_restaurant`, `fk_cart_items_dish_restaurant`) mathematically prevent inserting items into an empty (`NULL`-restaurant) cart or mixing restaurants.
- **Not independently DB-enforced:** Ensuring an **empty** cart (`0` items) always has `restaurant_id = NULL` (a direct `DELETE` of all `cart_items` without updating `carts` would leave a stale `restaurant_id`).
- **Why no database trigger:** Deferred constraint triggers add migration/debugging complexity without proportional benefit when all writes flow through one repository/service boundary.
- **Enforcement mechanism:** Every cart mutation executes inside one transaction locking the cart (`SELECT ... FROM carts WHERE id = :id FOR UPDATE`):
  - **Add first item:** set `carts.restaurant_id = dish.restaurant_id`, insert `cart_items`, bump `carts.version += 1`.
  - **Subsequent adds:** verify matching `restaurant_id`, upsert/increment `cart_items.quantity` (merging by `dish_id`, **never** `name`), bump `carts.version += 1`.
  - **Remove / clear last item:** delete row(s), check remaining count; if `0`, reset `carts.restaurant_id = NULL`; bump `carts.version += 1`.
  - Automated integration tests in Phase 2.5+ must explicitly verify that removing the final item resets `restaurant_id` to `NULL`.

### Preview & Replay-Protection Design (`order_previews`)
- **Option A Cart Pricing Note (Approved in Phase 3.5):** `cart_items` stores **no** `unit_price_snapshot` column. Active cart APIs compute `unit_price`, `line_total`, and `subtotal` dynamically from live `dishes.price` using SQL JOINs and `Decimal`. Immutable price snapshots belong strictly to `order_previews.items_snapshot` and `order_items.unit_price_snapshot`.
- **Mandatory Phase 3.6 Requirement — Price Drift Revalidation:** Preview creation and order confirmation MUST both revalidate live `dishes.price`. If any dish price changes after preview generation (detected via `cart_hash` mismatch or live price comparison), checkout MUST reject the stale preview and require a new preview and user confirmation rather than silently charging a different amount.
- **Chosen option:** Dedicated `order_previews` table with hashed opaque token (`token_hash = sha256(plaintext_token)`).
- **Alternatives rejected:**
  - *Inline columns on `carts`:* Cannot audit multiple previews, harder to prevent concurrent replay atomically, mixes transient checkout quotes with basket state.
  - *Stateless signed JWT only:* Cannot enforce **one-time consumption** or instant invalidation without server-side revocation storage anyway.

### Atomic Order-Confirmation Transaction (11 Steps)
All 11 steps execute inside **one PostgreSQL transaction** with consistent lock ordering (`order_previews` → `carts` → read `restaurants`/`dishes`) to prevent deadlocks:

1. **Validate preview ownership & lookup:** Hash the supplied plaintext preview token (`SHA-256`) and verify `order_previews.user_id == current_user.id`.
2. **Claim preview atomically:** Execute conditional update:
   ```sql
   UPDATE order_previews
   SET consumed_at = now()
   WHERE token_hash = :token_hash
     AND user_id = :current_user_id
     AND consumed_at IS NULL
     AND expires_at > now()
   RETURNING *;
   ```
   Zero rows returned ⇒ reject and roll back (invalid, unauthorized, expired, or already consumed).
3. **Lock active cart:** `SELECT * FROM carts WHERE id = :cart_id FOR UPDATE`.
4. **Validate cart state:** Confirm `carts.user_id == current_user.id`, `carts.status = 'active'`, `carts.version == preview.cart_version`, and recomputed `cart_hash == preview.cart_hash` (catches concurrent edits, price changes, or allergen updates post-preview).
5. **Revalidate availability:** Confirm `restaurants.is_active = true`, `restaurants.is_open = true` (plus `open_time`/`close_time` in `Asia/Kolkata` if live-clock mode is enabled), and `dishes.is_available = true` for every item.
6. **Revalidate dietary & allergen safety:** Re-check `user_profiles.diet` (using the Section 3.6 mapping) and `user_profile_allergens` (`NOT EXISTS`) against current dish records.
7. **Validate high-value confirmation:** If `preview.total_amount > Decimal('2000.00')`, require explicit `high_value_confirmed == True`. **If missing/false, abort and roll back** so step 2's `consumed_at` reverts to `NULL` — **a failed high-value confirmation never permanently consumes the preview.** Exact `₹2,000.00` does **not** trigger this check.
8. **Create `orders` row:** Persist authoritative totals, `preview_id`, `source_cart_id`, `delivery_address_snapshot`, `eta_minutes_snapshot`, and `high_value_confirmed` / `high_value_confirmed_at` (set using `now()` when `total_amount > 2000`).
9. **Create `order_items` snapshots:** Insert immutable purchase-time snapshots (`dish_name_snapshot`, `unit_price_snapshot`, `line_total_snapshot`, `veg_type_snapshot`, `jain_friendly_snapshot`, and alphabetically sorted `allergens_snapshot`).
10. **Mark cart checked out:** `UPDATE carts SET status = 'checked_out', version = version + 1, updated_at = now() WHERE id = :cart_id`.
11. **Commit transaction.** Any exception at steps 1–10 rolls back **all** changes, including step 2's preview claim.

**Concurrency behavior:**
- *Same preview token submitted twice concurrently:* Step 2's row-level write lock serializes both transactions. If tx A commits, tx B sees `consumed_at IS NOT NULL` and updates 0 rows (rejected cleanly). If tx A rolls back (e.g., missing high-value confirmation), tx B proceeds cleanly.
- *Two different valid previews for the same cart submitted concurrently:* Step 3's `SELECT ... FOR UPDATE` on `carts` serializes both; the second observes `carts.status = 'checked_out'` at step 4 and rolls back (`uq_orders_source_cart` acts as final DB safety net).

### ETA Calculation Clarification
`dataset/raw/README.md` specifies only: `ETA = prep_minutes + travel time from the restaurant's lat/lng to the user's address.`

- **Parallel preparation (`max(prep_minutes) + travel_minutes`):** Explicit **design interpretation** assuming a kitchen prepares multiple items concurrently (not a mandated challenge formula).
- **Distance calculation:** Great-circle **Haversine distance** (km) between `restaurants.(lat, lng)` and delivery `(lat, lng)` (casting `NUMERIC(9,6)` to `float` only during trigonometric math).
- **Travel-time estimation (design assumption, configurable):** `travel_minutes = ceil((haversine_km * road_factor / avg_speed_kmh) * 60) + handoff_minutes` (exact constants configured via `backend/app/core/` settings, not hardcoded as challenge facts).
- **When delivery coordinates are unavailable** (e.g., `/api/eval/token` profiles supplying `city` without `lat`/`lng`): Fall back deterministically to a configurable fixed `default_travel_minutes` (e.g., `15` min) so evaluation runs are reproducible and never fail due to missing coordinates, exposing a response flag/note indicating estimated travel time.

---

## 9. Order & Historical Snapshot Design

- **`orders`:** Links `user_id`, `restaurant_id`, `source_cart_id`, and `preview_id`. Persists `subtotal`, `delivery_fee`, `tax_amount`, `total_amount`, `delivery_address_snapshot`, `eta_minutes_snapshot`, `high_value_confirmed` + timestamp, `status`, lifecycle timestamps (`preparing_at`, `out_for_delivery_at`, `delivered_at` added as nullable `TIMESTAMPTZ` in Migration `0002` with chronological `CHECK` constraints; historical rows remain valid with `NULL`), and cancellation fields.
- **`order_items`:** Copies `dish_name_snapshot`, `unit_price_snapshot`, `line_total_snapshot`, `veg_type_snapshot`, `jain_friendly_snapshot`, and `allergens_snapshot` (`JSONB`) at confirmation time.
- **Catalog-change resilience:** If a restaurant later renames a dish, adjusts prices, edits allergens, closes (`is_open = false`), or deactivates (`is_active = false`), historical receipts remain 100% accurate and readable strictly from `orders` + `order_items` without relying on live `dishes` attributes. `ON DELETE RESTRICT` prevents hard-deleting referenced catalog records.

---

## 10. Authentication & Profile Design (`/api/eval/token`)

- **`/api/eval/token` payload:** `{diet, allergens, city, budget}`.
- **Storage flow (design only):**
  1. Create a `users` row with `is_eval_user = true`, `role = 'eval_user'`, `email = NULL`, `password_hash = NULL`.
  2. Create `user_profiles` row (`diet`, `city`, `budget`) and corresponding `user_profile_allergens` rows (validated against `allergens.code`).
  3. Generate cryptographically random opaque bearer token (`secrets.token_urlsafe(32)`), store **only** `sha256(token).hexdigest()` in `auth_tokens.token_hash` with `token_scope = 'eval'` and short `expires_at`.
  4. Return plaintext bearer token once in the API response.
- **Why hashed opaque tokens instead of plaintext:**
  - If the database or a backup leaks, hashed tokens cannot be replayed against the API.
  - SHA-256 (without slow bcrypt/Argon2) is cryptographically sound for high-entropy 256-bit random tokens and keeps per-request auth lookups fast (`uq_auth_tokens_hash`). Low-entropy human passwords on `users.password_hash` must still use **Argon2id/bcrypt**.
- **Alternative considered (JWT):** Stateless JWT avoids a DB lookup per request, but cannot be revoked immediately without a server-side denylist/`jti` table. Opaque tokens in `auth_tokens` give simpler, immediate revocation and scope auditing at negligible latency for this scale.

---

## 11. Order Lifecycle *(Conceptual — Not Implemented)*

```mermaid
stateDiagram-v2
    [*] --> confirmed : valid preview consumed
    confirmed --> preparing : restaurant accepts
    confirmed --> cancelled : user/system cancels
    preparing --> out_for_delivery : dispatched
    preparing --> cancelled : restaurant/system cancels (policy)
    out_for_delivery --> delivered : completed
    delivered --> [*]
    cancelled --> [*]
```

- **Valid statuses:** `confirmed`, `preparing`, `out_for_delivery`, `delivered`, `cancelled`.
- **Cancellation policy (conceptual, enforced in service layer):**
  - `confirmed`: Cancellable by owning user or system.
  - `preparing`: Restricted (policy decision: allow only with reason / admin / restaurant, or disallow after prep starts — finalize before implementing Orders service).
  - `out_for_delivery`, `delivered`, `cancelled`: **Never** cancellable.
- *Note:* Unconfirmed previews live in `order_previews`, not as half-baked `pending_confirmation` rows in `orders` — keeping `orders` strictly for committed orders.

---

## 12. Database vs. Service-Layer Responsibility Matrix

| Rule | Enforcement Layer | Exact Mechanism |
| --- | --- | --- |
| Referential integrity (`restaurant`, `dish`, `allergen`, `user`, `cart`, `preview`) | **Database** | `NOT NULL` + FK constraints (`ON DELETE RESTRICT` / `CASCADE` where dependent). |
| Positive quantities & prices | **Database** | `CHECK (quantity > 0 AND quantity <= 100)`, `CHECK (price > 0)`, `CHECK (unit_price_snapshot > 0)`. |
| Valid budget (`NULL` = unlimited; `0` invalid) | **Database** | `CHECK (budget IS NULL OR budget > 0)` on `user_profiles`. |
| Valid token & cart hashes (SHA-256 hex) | **Database** | `CHECK (token_hash ~ '^[0-9a-f]{64}$')` on `auth_tokens` and `order_previews`; `CHECK (cart_hash ~ '^[0-9a-f]{64}$')` on `order_previews`. |
| Timestamp ordering & coordinate pairing | **Database** | `updated_at >= created_at`, `expires_at > created_at`, `revoked_at >= created_at`, `consumed_at >= created_at`, `(delivery_lat IS NULL) = (delivery_lng IS NULL)`. |
| Valid ratings (`0.0`–`5.0`) & coords | **Database** | `CHECK` range constraints on `NUMERIC(2,1)` / `NUMERIC(9,6)`. |
| Valid dietary values & Jain ⇒ veg | **Database** | `dishes.veg_type IN ('veg','egg','nonveg')`, `NOT jain_friendly OR veg_type = 'veg'`, `user_profiles.diet IN ('veg','jain','eggetarian','nonveg')`. |
| Spice level (`0`–`5`) & price band (`1`–`4`) | **Database** | `CHECK` range constraints matching observed data (`0`–`5`) and README (`1`–`4`). |
| At most one active cart per user | **Database** | Partial unique index `uq_carts_one_active_per_user`. |
| Cart restaurant consistency | **Both** | DB composite FKs guarantee invariant; service validates cleanly and returns user-friendly errors. |
| Empty-cart invariant (`0` items ⇒ `restaurant_id IS NULL`) | **Service (authoritative)** | DB blocks items in `NULL`-restaurant carts; service resets `restaurant_id = NULL` inside `SELECT ... FOR UPDATE` tx when last item is removed (no triggers). |
| Cross-entity preview/order ownership & restaurant consistency | **Both** | DB composite FKs `(cart_id, user_id, restaurant_id)` & `(preview_id, user_id, restaurant_id)` (+ 4-col FK when `source_cart_id IS NOT NULL`); service validates caller bearer `user_id`. |
| Duplicate dish names permitted | **Database (omission)** | No `UNIQUE(restaurant_id, name)` constraint. |
| Restaurant availability (`is_open` & `open_time`/`close_time`) | **Service (authoritative)** | Checked dynamically during add-to-cart, preview, and order confirmation; DB stores flags/times. |
| Allergen restrictions & diet matching | **Both** | DB enforces valid allergen vocabulary & join integrity; service enforces exclusion and refuses unsafe requests. |
| Price, tax, delivery-fee & ETA calculations | **Both** | Service computes authoritatively using `Decimal` (`ROUND_HALF_UP`); DB `CHECK` enforces arithmetic equality (`total = subtotal + delivery_fee + tax`, `line_total = unit_price * qty`). |
| Preview expiry (`expires_at > now()`) | **Service (authoritative)** | Checked inside atomic `UPDATE ... WHERE expires_at > now()` query; DB stores `expires_at`. |
| Preview replay prevention | **Both** | DB `uq_orders_preview_id` + atomic `consumed_at IS NULL` update in service transaction. |
| Preview staleness (`cart_version`, `cart_hash`) | **Service (authoritative)** | Checked under `SELECT ... FOR UPDATE` inside checkout transaction. |
| High-value confirmation (`> ₹2,000`) | **Both** | Service blocks placement unless second confirmation supplied; DB `CHECK (total_amount <= 2000 OR high_value_confirmed = true)` adds defense-in-depth. |
| Order status enum values | **Database** | `CHECK (status IN (...))` + `cancelled_at` consistency check. |
| Order status transitions & cancellation eligibility | **Service (authoritative)** | State-machine validation inside transactional update (with `SELECT ... FOR UPDATE` on `orders`). |
| Prompt-injection resistance | **Service / Agent boundary** | Deterministic service validation ignores untrusted text inside `restaurants.description`. |

---

## 13. Alternatives & Trade-offs Summary

- **Normalized allergen tables vs. `TEXT[]`/`JSONB`:** Slight join overhead on writes/reads, traded for strict FK vocabulary safety and indexed exclusion queries (`NOT EXISTS`).
- **`NUMERIC(10,2)` vs. `INTEGER` for money:** Slightly more care in Python (`Decimal` instead of `int`), traded for exact tax/fee/discount support without schema rewrites.
- **Dedicated `order_previews` vs. inline `carts` columns:** One extra table, traded for atomic replay protection, `cart_version`/`cart_hash` safety, hashed tokens, and audit history.
- **Composite FK on `cart_items` (`restaurant_id` duplicated):** One extra 16-byte column, traded for unbreakable DB-level single-restaurant cart integrity.
- **Opaque hashed `auth_tokens` vs. stateless JWT:** One indexed PK/unique lookup per request, traded for instant revocation and zero leaked plaintext tokens.
- **`VARCHAR + CHECK` vs. native PG `ENUM`:** Slightly looser storage (still validated identically), traded for painless Alembic migrations.
- **Omitting `pending_confirmation` from `orders.status`:** Moves unconfirmed state cleanly into `order_previews`, keeping `orders` strictly for committed orders.

---

## 14. Unresolved Decisions Review (Before Phase 2.5)

| # | Decision | Blocker Before Phase 2.5? | Recommended MVP Default | Rationale | Origin |
| --- | --- | --- | --- | --- | --- |
| 1 | **Delivery fee & tax formula** | No (config-level; schema already stores `NUMERIC(10,2)`) | `delivery_fee = 0.00`, `tax_amount = 0.00` during initial MVP/evals (configurable via settings) | Keeps `total_amount == subtotal` simple and predictable against `intents.json` `max_total` (`150`/`300`/`350`) assertions until pricing rules are confirmed. | Design assumption |
| 2 | **Preview TTL duration** | No (config-level) | `10` minutes (`PREVIEW_TTL_SECONDS = 600`) | Long enough for human/agent two-step confirmation; short enough to limit stale-price exposure. | Design assumption |
| 3 | **Cancellation during `preparing`** | No (service-layer policy, not DDL) | User-cancellable only while `confirmed`; disallow user cancel once `preparing` starts (admin/system override optional) | Matches typical delivery semantics and prevents food-waste ambiguity during MVP. | Design assumption |
| 4 | **ETA speed / missing coords** | No (service-layer config) | Haversine + configurable road factor/speed (`max(prep_minutes) + travel_minutes`); deterministic `default_travel_minutes = 15` when coords are `NULL` | Reproducible across evals where `/api/eval/token` profiles omit coordinates. | Challenge requires `prep_minutes + travel time`; exact formula & fallback are design assumptions |
| 5 | **Live clock vs. `is_open` gating** | No (service-layer config) | Gate authoritatively on `is_open = true` during evals; keep `Asia/Kolkata` `open_time`/`close_time` check behind a configurable toggle (default `false` in eval mode) | Challenge explicitly states `is_open: false` must reject orders; live-clock gating would make automated tests flaky depending on run time. | `is_open: false` is a challenge requirement; toggle mode is a design assumption |
| 6 | **One-time address override at preview** | No (schema already snapshots `delivery_address_snapshot` on `order_previews` & `orders`) | Allow optional `delivery_address` parameter on preview creation without mutating `user_profiles.delivery_address` | Supports ordering to an office/friend safely while preventing prompt-injection hijacks from persisting to the profile. | Design assumption |
| 7 | **Auth-token TTL & cleanup** | No (config-level) | `'eval'`: `24h`, `'api'`: `24h`, `'mcp'`: `7d` (revocable anytime); periodic cleanup script/job deletes expired rows later | Balances convenience during eval runs with bounded token lifetime and zero plaintext exposure. | Design assumption |
| 8 | **Allergen snapshot ordering** | No (service/ingestion rule) | Lowercase, deduplicate, validate against `allergens.code`, and **sort alphabetically** in `order_items.allergens_snapshot` and `cart_hash` | Raw data has `296` unsorted dishes; deterministic sorting guarantees stable `cart_hash` comparisons and reproducible snapshots. | Design assumption (raw files preserved) |
| 9 | **Password hashing library** | **Yes before auth impl.** (not a DB DDL blocker) | Replace unmaintained `passlib` in `backend/requirements.txt` with `pwdlib[argon2]` (or `argon2-cffi`) before implementing login | Avoids known `passlib` + `bcrypt >= 4.1` / Python `3.13` incompatibilities noted in Phase 1 audit. | Engineering hygiene |
| 10 | **Raw dataset Git tracking policy** | **Yes before committing Phase 2** (not a DB blocker) | Commit extracted `dataset/raw/` files (~1 MB total) or keep ZIP only — confirm preference explicitly before next commit | Small total footprint makes reproducible local cloning effortless, unless challenge terms forbid redistributing the archive. | Repo governance |

*Product decisions above remain **recommendations pending your approval** — none are silently locked into application code.*

---

## 15. Recommended Implementation Sequence for Phase 2.5

1. **Database runtime & config (`backend/app/core/`):** `pydantic-settings` config, SQLAlchemy 2.x engine/session factory, `DeclarativeBase` with naming conventions (`pk_`, `fk_`, `uq_`, `ck_`, `idx_`).
2. **Local PostgreSQL service (`docker-compose.yml`):** Add PostgreSQL service with healthcheck, named volume, and `.env` placeholders.
3. **SQLAlchemy models (`backend/app/models/`):** Implement tables in dependency order (`allergens` → `restaurants` → `dishes` → `dish_allergens` → `users` → `user_profiles` → `user_profile_allergens` → `auth_tokens` → `carts` → `cart_items` → `order_previews` → `orders` → `order_items`).
4. **Alembic initialization & initial migration:** Generate and review the first migration against this spec (verifying partial unique index, composite FKs, and `CHECK` constraints explicitly!).
5. **Idempotent seed script:** Load `restaurants.json` and `dishes.json` via upsert preserving original IDs, seeding `allergens`, parsing `open_hours` → `open_time`/`close_time`, and verifying exact counts (`120` restaurants, `3,000` dishes, `7` allergens, `8` prompt-injection descriptions intact).
6. **Database constraint tests (`backend/tests/`):** Verify duplicate dish names succeed, `spice_level = 0` succeeds, `spice_level = 6` fails, cross-restaurant `cart_items` fail, two active carts per user fail, duplicate `preview_id` on `orders` fails, and `total_amount > 2000` without `high_value_confirmed` fails.
