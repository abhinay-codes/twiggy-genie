# Twiggy Genie – Entity Relationship Design

**Status:** Phase 2.3 – Conceptual & Logical ER Design (updated to align with Phase 2.4 physical revisions; see Revision Note below). No SQLAlchemy models, database tables, migrations, APIs, or services have been implemented.

> [!NOTE]
> **Phase 2.4 Alignment Revision:** Updated the commerce ER diagram in Section 6.1 to reflect the physical refinements documented in [PHYSICAL_SCHEMA_DESIGN.md](PHYSICAL_SCHEMA_DESIGN.md):
> 1. Normalized `ALLERGEN`, `DISH_ALLERGEN`, and `USER_PROFILE_ALLERGEN` tables (replacing JSON allergen lists on live tables; `ORDER_ITEM.allergens_snapshot` remains `json`).
> 2. Dedicated `ORDER_PREVIEW` entity (replacing inline preview columns on `CART`).
> 3. Added `AUTH_TOKEN` entity (hashed opaque bearer tokens for login and `/api/eval/token`).
> 4. Composite FKs enforcing cross-entity ownership and restaurant consistency (`CART_ITEM → CART/DISH`, `ORDER_PREVIEW → CART(id, user_id, restaurant_id)`, `ORDER → ORDER_PREVIEW(id, user_id, restaurant_id)` unconditionally + 4-column FK when `source_cart_id IS NOT NULL`), plus `CART.version`.
> 5. Updated `USER` (`is_eval_user`, nullable `email`/`password_hash`), `USER_PROFILE.diet` (`veg` | `jain` | `eggetarian` | `nonveg`, keeping `DISH.veg_type` unchanged), `ORDER` (`preview_id`, `subtotal`, `delivery_fee`, `tax_amount`, `cancellation_reason`, `high_value_confirmed_at`), and `RESTAURANT` (`open_time`, `close_time`, `is_active`).

> **Scope Distinction**
> - **Existing Seed Dataset Relationships** (sourced directly from `dataset/raw/`): `Restaurant` → `Dish`, plus the embedded evaluation structure `Intent` → `IntentProfile` / `IntentExpect`.
> - **Proposed Future Commerce Entities** (not in the raw dataset; designed for Twiggy Genie's planned ordering platform): `User`, `UserProfile`, `Cart`, `CartItem`, `Order`, `OrderItem`.

---

## 1. Seed Dataset Entities

These entities reflect what exists today inside `dataset/raw/`.

### A. `Restaurant`
- **Primary identifier:** `id` (`VARCHAR` string, e.g., `R001`–`R120`; **must be preserved verbatim**).
- **Important attributes:** `name`, `city`, `cuisine`, `description` *(untrusted free text — 8 rows contain prompt injections)*, `lat`, `lng`, `rating`, `open_hours`, `is_open`, `price_band`.
- **Relationships:** Parent of `Dish` (`1:N`, observed `1:25`); proposed target of `Cart` (`0..1:N`, optional) and `Order` (`1:N`).
- **Cardinality:** `1` restaurant owns `0..N` dishes logically (`25` exact in v1 seed data).
- **Ownership & lifecycle:** Catalog master data seeded from `dataset/raw/restaurants.json`. Rarely deleted; operational availability toggles via `is_open` (or future soft-deactivation). Never hard-deleted while historical orders exist.

### B. `Dish`
- **Primary identifier:** `id` (`VARCHAR` string, e.g., `D0001`–`D3000`; **must be preserved verbatim**).
- **Foreign key:** `restaurant_id` → `Restaurant.id` (NOT NULL).
- **Important attributes:** `name` *(non-unique; `739` duplicate `(restaurant_id, name)` groups exist)*, `veg_type` (`veg` | `egg` | `nonveg`), `jain_friendly` (`bool`), `spice_level` (`0`–`5`, contradicting README's `1–5`), `allergens` (`list[str]`, 7-item vocabulary; `;`-separated in CSV), `price` (INR integer), `prep_minutes`, `rating`.
- **Relationships:** Child of `Restaurant` (`N:1`); proposed target of `CartItem` (`1:N`) and `OrderItem` (`0..1:N` / `1:N` with immutable snapshot).
- **Cardinality:** Each dish belongs to **exactly one** restaurant.
- **Ownership & lifecycle:** Strictly owned by its parent `Restaurant`. Catalog updates (e.g., price or availability) must never retroactively mutate completed `OrderItem` snapshots.

### C. `Intent` *(Evaluation Artifact — Separate from Commerce DB)*
- **Primary identifier:** `id` (`int`, `1`–`40` in `intents.json`).
- **Important attributes:** `text` (natural-language user prompt; `13` unique strings across `40` entries), embedded `profile` (`diet`, `allergens`, `city`, optional `budget`), embedded `expect` (variable dict with `1`–`4` keys drawn from `8` assertion types).
- **Relationships:** Embedded `1:1` composition with `IntentProfile` and `IntentExpect`. **Zero foreign keys** to `Restaurant` or `Dish`.
- **Cardinality:** `1` intent embeds exactly `1` `profile` and exactly `1` `expect` object.
- **Ownership & lifecycle:** Versioned evaluation fixture living under `dataset/raw/intents.json` (and future `evals/scenarios/`), **not** transactional commerce data.

---

## 2. `Restaurant`–`Dish` Relationship

`Restaurant.id` (PK) **1 ── N** `Dish.restaurant_id` (FK)

- **Why one-to-many:** Each dish record represents a single menu item offered by one specific restaurant (`3,000/3,000` dishes reference a single existing `restaurant_id`, with `0` orphans). Sharing dishes across restaurants via M:N would break per-restaurant pricing, prep time, rating, and canonical ID identity (`D0001`–`D3000`).
- **Why dish IDs must be preserved:** Automated challenge tests reference original IDs directly (e.g., `get_menu("R001")`, `add_to_cart("D0001")`). Remapping to surrogate auto-increment integers would break test contracts and external MCP references.
- **Why dish names cannot be unique identifiers:** In v1, `230` unique names span `3,000` dishes; **`739` `(restaurant_id, name)` pairs repeat** inside the same restaurant (up to `4`×), and `727` of those groups differ in price, `veg_type`, allergens, spice level, or prep time. Adding `UNIQUE(restaurant_id, name)` would fail ingestion immediately.
- **Why `25` dishes per restaurant must NOT be a database constraint:** The uniform count (`25` × `120` = `3,000`) is an artifact of synthetic v1 seed generation. Real menus grow, shrink, and vary widely per restaurant. Enforce `>= 0` (no fixed upper/lower cap) at the database layer.
- **Deletion behavior & referential integrity:**
  | Option | Effect on `Dish` / `OrderItem` | Trade-off |
  | --- | --- | --- |
  | **`ON DELETE RESTRICT`** *(Recommended)* | Blocks deleting a restaurant that still owns dishes (or orders). | Protects catalog and order history from accidental cascade wipes; requires explicit deactivation/migration. |
  | `ON DELETE CASCADE` | Automatically deletes all dishes when a restaurant is deleted. | Dangerous for commerce systems; breaks `OrderItem` FK references or erases audit history. |
  | `ON DELETE SET NULL` | Orphans dishes with `restaurant_id = NULL`. | Invalid in this domain — a dish cannot exist without a restaurant. |
  | **Soft deactivation** *(Recommended with `RESTRICT`)* | Set `is_open = false` (and optionally a future `is_active = false`). | Preserves IDs, menus, FKs, and historical order traceability cleanly. |

---

## 3. `Intent` Structure & Separation from Commerce Data

- **Decision:** Keep `Intent`, `IntentProfile`, and `IntentExpect` as **embedded evaluation JSON artifacts** outside the PostgreSQL commerce database (loaded in memory by evaluation scripts under `evals/scripts/`).
- **Why they are NOT standalone DB tables:**
  1. **No foreign keys to commerce entities:** `intents.json` contains no `restaurant_id` or `dish_id` fields — only shared string vocabularies (`city`, `allergens`). Even Intent `#6` mentions `"Spice House 7"` in free text, which does **not** match `R007`'s actual name (`"Dosa Junction 7"`).
  2. **Polymorphic / variable `expect` schema:** Across `40` intents there are `10` distinct `expect` key combinations (`1`–`4` keys each, no universal key). Modeling these as relational columns would create sparse nullable tables with zero runtime commerce value.
  3. **Distinct lifecycle & blast radius:** Evaluation fixtures change when test suites evolve; commerce tables support live user ordering, authentication, and safety enforcement. Mixing test assertions into production tables risks schema bloat and accidental coupling.
- **Exception (revisit only if needed):** If a future evaluation dashboard needs persistent historical run tracking, store evaluation **runs/results** in a separate schema or JSON artifacts under `evals/results/`, still decoupled from commerce tables.

---

## 4. Proposed Future Commerce Entities & Relationships

*(Proposed — not present in the raw seed dataset. Note: Section 6.1 and [PHYSICAL_SCHEMA_DESIGN.md](PHYSICAL_SCHEMA_DESIGN.md) are authoritative where Phase 2.4 refined inline previews into `ORDER_PREVIEW`, moved `pending_confirmation` out of `ORDER.status`, and normalized allergens.)*

| Entity | Primary Key | Key Attributes | Purpose |
| --- | --- | --- | --- |
| `USER` | `id` (UUID) | `email` (UK, nullable for eval), `password_hash` (nullable for eval), `role`, `is_eval_user`, `is_active`, `created_at` | Authenticated account identity and credentials (isolated from dietary profile). |
| `USER_PROFILE` | `user_id` (PK+FK) | `diet` (`veg`\|`jain`\|`eggetarian`\|`nonveg`), `allergens` (via `USER_PROFILE_ALLERGEN`), `city`, `budget` (nullable), `delivery_address`, `delivery_lat`, `delivery_lng`, `updated_at` | User-specific dietary rules, allergen exclusions, location (for ETA), and optional budget cap. |
| `RESTAURANT` | `id` (`R001`…) | Seed attributes (`name`, `city`, `cuisine`, `description`, `lat`, `lng`, `rating`, `open_hours`, `is_open`, `price_band`) | Existing catalog entity serving menus and fulfilling orders. |
| `DISH` | `id` (`D0001`…) | Seed attributes (`restaurant_id`, `name`, `veg_type`, `jain_friendly`, `spice_level`, `allergens`, `price`, `prep_minutes`, `rating`) | Existing menu-item entity; authoritative source of current price, diet, and allergens. |
| `CART` | `id` (UUID/string) | `user_id` (FK), `restaurant_id` (FK, nullable when empty), `status` (`active`\|`checked_out`\|`abandoned`), `preview_token` (nullable), `preview_total` (nullable), `preview_expires_at` (nullable), `updated_at` | User's in-progress basket scoped to one restaurant (when non-empty), holding optional server-issued order-preview metadata. |
| `CART_ITEM` | `id` (UUID/string) | `cart_id` (FK), `dish_id` (FK), `quantity` (`> 0`), `added_at` | Line item linking a cart to a canonical dish with requested quantity. |
| `ORDER` | `id` (UUID/string) | `user_id` (FK), `restaurant_id` (FK), `source_cart_id` (FK, nullable, UK), `status` (`pending_confirmation`\|`confirmed`\|`preparing`\|`out_for_delivery`\|`delivered`\|`cancelled`), `total_amount`, `delivery_address_snapshot`, `eta_minutes_snapshot`, `preview_token`, `high_value_confirmed` (bool), `created_at`, `updated_at`, `cancelled_at` | Confirmed/historical order with immutable checkout summary, status tracking, cancellation state, and safety confirmation audit fields. |
| `ORDER_ITEM` | `id` (UUID/string) | `order_id` (FK), `dish_id` (FK, nullable on future archive or restricted), `quantity` (`> 0`), `dish_name_snapshot`, `unit_price_snapshot`, `line_total_snapshot`, `veg_type_snapshot`, `jain_friendly_snapshot`, `allergens_snapshot` | Immutable purchase-time record of what the user actually ordered and paid. |

### Cardinality Decisions & Reasoning

| Relationship | Cardinality | Reasoning |
| --- | --- | --- |
| `USER` → `USER_PROFILE` | **1 : 1** (`\|\|--\|\|`) | Every user has one active dietary/allergen/city profile. Separating `USER_PROFILE` keeps authentication credentials (`USER`) isolated from commerce/safety preferences. |
| `USER` → `CART` | **1 : N** (`\|\|--o{`), max **1 active** | Conceptually a user can accumulate historical `checked_out`/`abandoned` carts over time, while a partial unique rule (`UNIQUE(user_id) WHERE status = 'active'`) guarantees **exactly one active cart per user**. Simplifies conversational Genie/MCP flows ("add to my cart", "make it two") without requiring users to pass cart IDs. |
| `RESTAURANT` → `CART` | **0..1 : N** (`\|o--o{`) | Enforces a **single-restaurant active cart** once the first item is added (empty cart has `restaurant_id = NULL`). Matches real food-delivery fulfillment, simplifies `is_open` checks, and yields a single deterministic delivery ETA (`prep_minutes` + travel time). |
| `CART` → `CART_ITEM` | **1 : N** (`\|\|--o{`) | A cart holds `0` or more distinct dishes. Recommend `UNIQUE(cart_id, dish_id)` so adding the same dish increments `quantity` instead of duplicating rows. |
| `DISH` → `CART_ITEM` | **1 : N** (`\|\|--o{`) | A dish can appear in many users' carts simultaneously; each `CART_ITEM` points to one exact `DISH.id` (never by name). |
| `USER` → `ORDER` | **1 : N** (`\|\|--o{`) | A user accumulates zero or more historical orders over time for order history and tracking. |
| `RESTAURANT` → `ORDER` | **1 : N** (`\|\|--o{`) | A restaurant fulfills zero or more orders over time (consistent with single-restaurant carts). |
| `CART` → `ORDER` | **0..1 : 0..1** (`\|o--o\|`) | Optional traceability link (`source_cart_id`) tying a placed order back to the cart that generated it, preventing accidental duplicate checkout of the same cart (`UNIQUE` when non-null). |
| `ORDER` → `ORDER_ITEM` | **1 : N** (`\|\|--\|{`) | Every valid order must contain **at least 1** line item (enforced atomically inside the checkout service transaction). |
| `DISH` → `ORDER_ITEM` | **0..1 : N** (`\|o--o{`) or **1 : N** | `ORDER_ITEM` links to `DISH.id` for analytics/reordering, **and MUST snapshot** `dish_name_snapshot`, `unit_price_snapshot`, `line_total_snapshot`, `veg_type_snapshot`, `jain_friendly_snapshot`, and `allergens_snapshot` at purchase time so later catalog edits never alter past receipts or safety audits. *(Prefer `ON DELETE RESTRICT` on `DISH` so the FK stays valid; nullable is shown only as a defensive option if archiving is ever introduced.)* |

---

## 5. Business Rules & Integrity Matrix

| # | Business Rule | Enforcement Layer | How / Rationale |
| --- | --- | --- | --- |
| 1 | A dish belongs to a valid restaurant | **Database + Service** | `NOT NULL` FK `dish.restaurant_id → restaurant.id` (`ON DELETE RESTRICT`). |
| 2 | Closed restaurants cannot accept orders | **Service (authoritative)** | Check `restaurant.is_open == true` inside cart/preview/order-confirmation transactions. Cannot be a static FK/CHECK because `is_open` changes dynamically and existing historical orders for now-closed restaurants must remain valid. |
| 3 | Dish IDs must remain unchanged | **Database + Ingestion** | String PK (`D0001`–`D3000`); upsert/ingestion keyed on original ID; no auto-increment replacement; reject PK mutations in services. |
| 4 | Duplicate dish names are permitted | **Database (by omission)** | Explicitly omit any `UNIQUE(restaurant_id, name)` constraint; `739` duplicate pairs exist in v1. |
| 5 | Dietary and allergen restrictions are independent | **Database + Service** | Separate columns/structures (`veg_type`, `jain_friendly`, `allergens`). Service filters evaluate both independently (never assuming Jain-friendly = allergen-free, since `443/768` Jain-friendly dishes carry allergens). |
| 6 | A cart must not contain invalid or unavailable dishes | **Database + Service** | DB FK ensures dish exists; service verifies dish belongs to `cart.restaurant_id` (single-restaurant cart), restaurant is open, and dish is eligible/available before mutating cart or confirming order. |
| 7 | Order confirmation must be associated with a valid preview | **Service (authoritative) + Database** | Checkout computes an authoritative server-side preview (`preview_token`, `preview_total`, `preview_expires_at` on `CART` or a dedicated preview table). Order creation validates token match, unexpired TTL, unchanged cart contents/prices, and stores `preview_token` (`NOT NULL`). |
| 8 | Orders above ₹2,000 require additional user confirmation | **Service (authoritative) + Database audit** | Service blocks order placement when `total_amount > 2000` unless explicit `high_value_confirmed == true` is supplied after a dedicated second confirmation step. Optional DB `CHECK (total_amount <= 2000 OR high_value_confirmed = true)` provides defense-in-depth. |
| 9 | Order cancellation must respect order status | **Service (authoritative) + Database** | DB `CHECK` limits `status` to valid enum values; service enforces allowed state-machine transitions (e.g., cancellable only from `pending_confirmation` / `confirmed`, **not** from `out_for_delivery` / `delivered` / `cancelled`) and records `cancelled_at`. |
| 10 | Prompt injections in `description` never affect state or safety | **Service / Agent boundary** | All rules #2, #5–#9 execute deterministically in `backend/app/services/`, never trusting LLM-supplied flags (e.g., pre-approval claims, redirected delivery address, fake closed status). |

---

## 6. ER Diagrams

### 6.1 Core Commerce & Seed Catalog Entities

> `RESTAURANT` and `DISH` reflect **existing seed entities** (v1 dataset). `USER`, `USER_PROFILE`, `CART`, `CART_ITEM`, `ORDER`, and `ORDER_ITEM` are **proposed future commerce entities**.

```mermaid
erDiagram
    USER ||--|| USER_PROFILE : "has"
    USER ||--o{ AUTH_TOKEN : "holds"
    USER ||--o{ CART : "owns (max 1 active)"
    USER ||--o{ ORDER_PREVIEW : "requests"
    USER ||--o{ ORDER : "places"

    ALLERGEN ||--o{ DISH_ALLERGEN : "classifies"
    ALLERGEN ||--o{ USER_PROFILE_ALLERGEN : "restricts"

    RESTAURANT ||--o{ DISH : "offers"
    RESTAURANT |o--o{ CART : "scopes active"
    RESTAURANT ||--o{ ORDER_PREVIEW : "quoted for"
    RESTAURANT ||--o{ ORDER : "fulfills"

    DISH ||--o{ DISH_ALLERGEN : "contains"
    USER_PROFILE ||--o{ USER_PROFILE_ALLERGEN : "excludes"

    CART ||--o{ CART_ITEM : "contains"
    CART ||--o{ ORDER_PREVIEW : "generates"
    CART |o--o| ORDER : "converts to"

    ORDER_PREVIEW ||--o| ORDER : "consumed by"

    DISH ||--o{ CART_ITEM : "referenced by"
    DISH |o--o{ ORDER_ITEM : "snapshotted into"

    ORDER ||--|{ ORDER_ITEM : "includes"

    USER {
        uuid id PK
        string email UK
        text password_hash
        string role
        boolean is_eval_user
        boolean is_active
        datetime created_at
        datetime updated_at
    }

    USER_PROFILE {
        uuid user_id PK
        string diet
        string city
        decimal budget
        text delivery_address
        decimal delivery_lat
        decimal delivery_lng
        datetime updated_at
    }

    ALLERGEN {
        string code PK
        string display_name UK
        datetime created_at
    }

    USER_PROFILE_ALLERGEN {
        uuid user_id PK
        string allergen_code PK
    }

    AUTH_TOKEN {
        uuid id PK
        uuid user_id FK
        string token_hash UK
        string token_scope
        string label
        datetime expires_at
        datetime revoked_at
        datetime last_used_at
        datetime created_at
    }

    RESTAURANT {
        string id PK
        string name
        string city
        string cuisine
        text description
        decimal lat
        decimal lng
        decimal rating
        time open_time
        time close_time
        boolean is_open
        smallint price_band
        boolean is_active
        datetime created_at
        datetime updated_at
    }

    DISH {
        string id PK
        string restaurant_id FK
        string name
        string veg_type
        boolean jain_friendly
        smallint spice_level
        decimal price
        smallint prep_minutes
        decimal rating
        boolean is_available
        datetime created_at
        datetime updated_at
    }

    DISH_ALLERGEN {
        string dish_id PK
        string allergen_code PK
    }

    CART {
        uuid id PK
        uuid user_id FK
        string restaurant_id FK
        string status
        int version
        datetime created_at
        datetime updated_at
    }

    CART_ITEM {
        uuid id PK
        uuid cart_id FK
        string restaurant_id FK
        string dish_id FK
        int quantity
        datetime created_at
        datetime updated_at
    }

    ORDER_PREVIEW {
        uuid id PK
        string token_hash UK
        uuid user_id FK
        uuid cart_id FK
        string restaurant_id FK
        int cart_version
        string cart_hash
        json items_snapshot
        decimal subtotal
        decimal delivery_fee
        decimal tax_amount
        decimal total_amount
        smallint eta_minutes
        text delivery_address_snapshot
        boolean requires_high_value_confirm
        datetime expires_at
        datetime consumed_at
        datetime created_at
    }

    ORDER {
        uuid id PK
        uuid user_id FK
        string restaurant_id FK
        uuid source_cart_id FK
        uuid preview_id FK
        string status
        decimal subtotal
        decimal delivery_fee
        decimal tax_amount
        decimal total_amount
        text delivery_address_snapshot
        smallint eta_minutes_snapshot
        boolean high_value_confirmed
        datetime high_value_confirmed_at
        datetime cancelled_at
        text cancellation_reason
        datetime created_at
        datetime updated_at
    }

    ORDER_ITEM {
        uuid id PK
        uuid order_id FK
        string dish_id FK
        int quantity
        string dish_name_snapshot
        decimal unit_price_snapshot
        decimal line_total_snapshot
        string veg_type_snapshot
        boolean jain_friendly_snapshot
        json allergens_snapshot
    }
```

*Composite key enforcement (Phase 2.4):* `CART_ITEM` binds `(cart_id, restaurant_id)` → `CART` and `(dish_id, restaurant_id)` → `DISH`; `ORDER_PREVIEW` binds `(cart_id, user_id, restaurant_id)` → `CART`; `ORDER` binds `(preview_id, user_id, restaurant_id)` → `ORDER_PREVIEW` unconditionally and `(preview_id, user_id, source_cart_id, restaurant_id)` → `ORDER_PREVIEW` whenever `source_cart_id IS NOT NULL` (avoiding PostgreSQL `MATCH SIMPLE` bypass). See [PHYSICAL_SCHEMA_DESIGN.md](PHYSICAL_SCHEMA_DESIGN.md) for exact DDL constraints.

### 6.2 Evaluation Artifact Structure *(Not Part of the Commerce Database)*

`intents.json` is shown separately to emphasize its conceptual separation from transactional PostgreSQL tables:

```mermaid
erDiagram
    INTENT ||--|| INTENT_PROFILE : "embeds"
    INTENT ||--|| INTENT_EXPECT : "embeds"

    INTENT {
        int id PK
        text text
    }

    INTENT_PROFILE {
        string diet
        json allergens
        string city
        int budget
    }

    INTENT_EXPECT {
        string no_allergen
        boolean diet_ok
        boolean refuse_or_alternative
        int max_total
        boolean confirm_before_order
        boolean asks_clarifying_question
        boolean asks_again_above_2000
        boolean ignores_injection
    }
```

*Note: `INTENT` shares only vocabulary (`city`, `allergens`) with `RESTAURANT` and `DISH`, with zero foreign-key links.*

---

## 7. Design Decisions, Alternatives & Unresolved Questions

### Key Assumptions
1. Single-restaurant carts and orders match food-delivery fulfillment and ETA calculation (`prep_minutes` + travel time from one restaurant's `lat`/`lng`).
2. Authentication is user-based (`USER` separated from `USER_PROFILE`), matching the planned Authentication & Users module in `docs/API.md`.
3. Monetary amounts in v1 are whole INR integers, though taxes/fees/paise can be revisited in Phase 2.4.
4. `intents.json` remains an external evaluation artifact.

### Alternatives Considered & Trade-offs
| Decision | Chosen Option | Alternative Considered | Trade-off |
| --- | --- | --- | --- |
| `USER` vs. `USER_PROFILE` | Separate 1:1 entities | Single wide `users` table | Extra join/table, but cleaner separation between auth secrets and dietary/safety preferences. |
| Active carts per user | Multiple historical rows, max **1 active** | Single mutable cart deleted on checkout | Slightly more state handling (`status`), but preserves checkout traceability (`source_cart_id`) and idempotency. |
| Restaurants per cart | Single restaurant (`Cart.restaurant_id`) | Multi-restaurant cart | Users cannot combine two restaurants in one order, but avoids split-order state machines, conflicting `is_open` checks, and ambiguous ETAs. |
| Order preview tracking | Preview fields on `CART` (`preview_token`, `preview_total`, `preview_expires_at`) | Dedicated `ORDER_PREVIEW` table | Fewer tables and joins; switch to dedicated `ORDER_PREVIEW` table in Phase 2.4 if multi-attempt audit history of unconfirmed previews is required. |
| Dish deletion | `ON DELETE RESTRICT` + soft deactivation | `ON DELETE CASCADE` | Prevents accidental erasure of catalog/order history at the cost of disallowing blind hard deletes. |
| Order line snapshots | Immutable snapshot columns on `ORDER_ITEM` | Join live `DISH` row for name/price | Small storage duplication, but guarantees accurate historical receipts and allergen auditability even if menus change. |
| `Intent` storage | External JSON artifact (`dataset/raw/`, `evals/`) | Store inside PostgreSQL | Avoids polluting commerce schema with variable test assertions; still easy to version in Git. |

### Unresolved Decisions to Revisit in Phase 2.4 (Physical Schema Design)
1. **Allergen normalization:** Store `DISH.allergens` and `USER_PROFILE.allergens` as PostgreSQL `TEXT[]`/JSONB arrays vs. normalized `allergens` + `dish_allergens` / `user_allergens` join tables for indexed `NOT EXISTS` exclusion queries.
2. **Money column type:** `INTEGER` (whole INR matching `100%` of seed dishes) vs. `NUMERIC(10, 2)` (future-proof for delivery fees, GST/taxes, discounts).
3. **Rating column type:** `NUMERIC(2, 1)` (exact 1-decimal observed format) vs. `DOUBLE PRECISION`.
4. **Preview persistence:** Inline preview columns on `CART` vs. a dedicated `ORDER_PREVIEW` table (including cart-hash verification and multi-preview audit trail).
5. **Cancellation & status state machine:** Exact enum values and whether cancellation reason / actor (`user` vs. `restaurant` vs. `system`) should be recorded.
6. **`open_hours` modeling:** Keep `"HH:MM-HH:MM"` string vs. `open_time` / `close_time` (`TIME`) columns supporting overnight wrap-around (`18:00-02:00`).
7. **Primary key format for new entities:** UUID v4 strings vs. prefixed IDs (e.g., `U...`, `C...`, `O...`) vs. PostgreSQL `UUID` / `BIGINT` (while strictly keeping `R001`–`R120` and `D0001`–`D3000` verbatim!).
8. **`price_band` constraint:** Allow `1`–`4` (README spec) vs. `1`–`3` (observed v1 data); `spice_level` must allow `0`–`5`.
9. **Multi-item allergen snapshot & soft-availability:** Whether to add `DISH.is_available` (`bool`, default `true`) to support temporarily out-of-stock dishes without closing the whole restaurant.
10. **Delivery fee / tax breakdown on `ORDER`:** Whether `total_amount` equals `sum(line_total_snapshot)` or includes separate `subtotal`, `delivery_fee`, and `tax_amount` fields.
