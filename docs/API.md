# Twiggy Genie – REST API Reference

**Status:** Phase 5.3 – Backend REST APIs, remote MCP server (`/mcp`), and all eight commerce MCP tools (4 read + 4 write) implemented and verified. Genie LangGraph agent is added in Phase 6.

All APIs follow the layered architecture: `API (app/api/) → Service (app/services/) → Repository (app/repositories/) → SQLAlchemy Models (app/models/)`. Services are HTTP-agnostic and will be reused by future MCP tools and the Genie agent.

## Conventions

- **Authentication:** Protected endpoints require `Authorization: Bearer <token>`. Missing, malformed, invalid, expired, revoked, or inactive-user tokens return `401 Unauthorized` with `WWW-Authenticate: Bearer`. Every request validates freshly against PostgreSQL (no auth caching; `expires_at` is never extended); `last_used_at` updates are throttled to once per 5 minutes (`TOKEN_LAST_USED_THROTTLE`) via an atomic conditional `UPDATE`.
- **Money & Numbers:** Internal monetary arithmetic uses `Decimal` (`ROUND_HALF_UP` to `0.01`). Responses serialize monetary values, coordinates, and ratings as JSON numbers (`currency: "INR"`).
- **Timestamps:** All response timestamps are normalized to UTC (ISO 8601 `Z`).
- **Strict Request Bodies:** Mutation schemas enforce `extra="forbid"`, rejecting unknown or privileged fields (e.g., `user_id`, `role`, `price`, `total_amount`, `high_value_confirmed`) with `422 Unprocessable Entity`.
- **Error Responses:** FastAPI `{"detail": "..."}` JSON payloads (`400`, `401`, `403`, `404`, `409`, `422`, `503`).

---

## 1. System & Health

| Method & Path | Auth | Response | Description |
| --- | --- | --- | --- |
| `GET /health` | None | `200` | Application liveness probe (`status`, `service`, `environment`). |
| `GET /ready` | None | `200` / `503` | Database readiness probe executing `SELECT 1` without leaking secrets/traces. |

---

## 2. Authentication & Tokens

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `POST /api/eval/token` | None | `201` | Provisions an `eval_user` + profile and returns a fresh opaque bearer token **once** (`token_type: "bearer"`, `token_scope: "eval"`, **TTL: 24 hours**). Only the SHA-256 hex hash is persisted. |
| `POST /api/auth/revoke` | Bearer | `200` | Atomically revokes the caller's currently active bearer token (`status: "revoked"`). Concurrent revocations serialize via row locking (`FOR UPDATE`). |

`POST /api/eval/token` request fields:
- `diet`: `"veg" | "jain" | "eggetarian" | "nonveg"`
- `allergens`: list of canonical allergen codes (validated against `allergens`)
- `city`: non-blank string
- `budget`: optional positive number (`null` = unlimited)
- `delivery_address`, `delivery_lat`, `delivery_lng`: optional (lat/lng must both be present or both omitted)

---

## 3. User Profiles

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `POST /api/profiles` | None *(compatibility)* | `201` | Creates an `eval_user` account and profile (same fields as eval token + optional `email`). |
| `GET /api/profiles/{user_id}` | Bearer (owner) | `200` | Returns caller's profile (`403` if accessing another user's `user_id`). |
| `PUT /api/profiles/{user_id}` | Bearer (owner) | `200` | Updates caller's `diet`, `allergens`, `city`, `budget`, and delivery info (`403` if mismatch). |

> **Known limitation:** `POST /api/profiles` remains unauthenticated for Phase 3.3 compatibility; full account registration/login with passwords (`pwdlib[argon2]`) is not yet implemented.

Dietary mapping applied uniformly across cart and checkout:
- `veg` → `veg_type = 'veg'`
- `jain` → `veg_type = 'veg'` **and** `jain_friendly = true`
- `eggetarian` → `veg_type IN ('veg', 'egg')`
- `nonveg` → all categories
- **Allergen exclusions apply independently for every diet.**

---

## 4. Catalog (Restaurants, Menus & Dishes)

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `GET /api/restaurants` | None | `200` | Paginated active restaurants. Filters: `city`, `cuisine`, `is_open`, `min_rating` (`0–5`), `price_band` (`1–4`), `q` (safe substring search), `sort_by` (`rating`\|`name`\|`price_band`), `sort_order` (`asc`\|`desc`), `limit` (`1–100`, default `20`), `offset` (`>=0`). |
| `GET /api/restaurants/{restaurant_id}` | None | `200` | Active restaurant details including `open_time`, `close_time`, `open_hours`, verbatim `description`, and aggregated available `dish_count` (`404` if missing/inactive). |
| `GET /api/restaurants/{restaurant_id}/menu` | None | `200` | Paginated available dishes for an active restaurant. Filters: `veg_type`, `jain_friendly`, `min_spice`/`max_spice` (`0–5`), `exclude_allergen` (repeatable or comma-separated), `min_price`/`max_price`, `q`, `sort_by` (`rating`\|`price`\|`prep_minutes`\|`spice_level`\|`name`), `sort_order`, `limit`, `offset`. |
| `GET /api/dishes/{dish_id}` | None | `200` | Available dish details with restaurant summary and sorted `allergens` (`404` if missing/unavailable/inactive restaurant). |

---

## 5. Shopping Cart

All cart routes require `Authorization: Bearer <token>`. Under approved **Option A**, `cart_items` stores **no** price snapshot column; prices and totals are computed dynamically from live `dishes.price` via SQL JOINs and `Decimal`.

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `GET /api/cart` | Bearer | `200` | Returns the caller's active cart without creating a DB row on read (`id: null`, `version: 0`, `items: []`, `subtotal: 0.0` when empty). |
| `POST /api/cart/items` | Bearer | `200` | Adds `{dish_id, quantity (1..100), expected_version?}`. Increments quantity if the dish is already in the cart (cap `100`). Enforces active+open restaurant, dish availability, single-restaurant rule (`409`), and diet/allergen rules (`400`). |
| `PUT /api/cart/items/{item_id}` | Bearer | `200` | Updates `{quantity (1..100), expected_version?}` for an item in the caller's active cart (`404` for unknown/other user's item). |
| `DELETE /api/cart/items/{item_id}` | Bearer | `200` | Removes an item (`?expected_version=`). Removing the last item resets `restaurant_id = NULL` while keeping the cart active. |
| `DELETE /api/cart` | Bearer | `200` | Clears all items (`?expected_version=`), resets `restaurant_id = NULL`, keeps the cart active. |

---

## 6. Checkout Preview & Orders

All checkout and order routes require `Authorization: Bearer <token>`.

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `POST /api/checkout/preview` | Bearer | `201` | Optional `{delivery_address?}` one-time override (never mutates profile). Revalidates active+open restaurant, dish availability, and diet/allergens. Persists `items_snapshot`, canonical SHA-256 `cart_hash`, SHA-256 `token_hash` (plaintext `confirmation_token` returned once), ETA, totals, and **10-minute TTL**. |
| `POST /api/orders` | Bearer | `201` | `{preview_id, confirmation_token, high_value_confirmation_token?}`. Atomically claims the preview, locks the cart (`FOR UPDATE`), revalidates availability/diet/allergens/prices (`cart_version`, `cart_hash`, `subtotal`, `total_amount`), checks high-value confirmation when `total_amount > 2000.00`, inserts `orders` + immutable `order_items` snapshots, deletes `cart_items`, and marks cart `checked_out` (preserving `carts.restaurant_id` for `fk_order_previews_cart_user_rest`). |
| `GET /api/orders` | Bearer | `200` | Paginated orders belonging strictly to the caller (`limit` 1..100, `offset` >=0). |
| `GET /api/orders/{order_id}` | Bearer | `200` | Single order with immutable purchase-time snapshots (`404` if missing or owned by another user). |
| `GET /api/orders/{order_id}/track` | Bearer | `200` | Order status, ETA, `can_cancel`, and lifecycle `timeline` (`timestamp: null` for unrecorded/future steps; `404` for other users). |
| `POST /api/orders/{order_id}/cancel` | Bearer | `200` | Optional `{reason?}`. Locks order row (`FOR UPDATE`). Allowed only while `status == 'confirmed'` (`409` otherwise). **Idempotent** if already `cancelled` (preserves original `cancelled_at` and `cancellation_reason`). No refund/payment logic. |
| `POST /api/orders/{order_id}/simulate-next` | Bearer (`eval_user` only) | `200` | Guarded deterministic simulator. **Disabled by default** (`ENABLE_ORDER_SIMULATOR=false` → `403`). Requires **both** `is_eval_user == true` and `role == 'eval_user'` (`403` otherwise). Rejects any request body fields (`422`). Advances caller's order by at most one step (`confirmed → preparing → out_for_delivery → delivered`); terminal orders (`delivered`/`cancelled`) return `advanced: false` without mutating status or timestamps. |

### Order Lifecycle State Machine & Timestamps

```text
confirmed ──► preparing ──► out_for_delivery ──► delivered
    │
    └──► cancelled
```

- **Allowed transitions:** `confirmed → preparing → out_for_delivery → delivered`, and `confirmed → cancelled` (no skips, no backward transitions, no exits from `delivered`/`cancelled`).
- **Lifecycle timestamps (Migration `0002`):** Nullable UTC `TIMESTAMPTZ` columns `preparing_at`, `out_for_delivery_at`, and `delivered_at` on `orders` (historical rows remain valid with `NULL`). Timestamps are enforced chronologically, never overwritten, and exposed on `OrderResponse`, `OrderTrackingResponse`, and tracking `timeline` steps.
- **Why normal customers cannot advance order statuses:** Order fulfillment transitions are backend/restaurant events; exposing advancement to regular customers would allow bypassing cancellation guards and falsifying delivery state. To enable the simulator locally for evaluation, set `ENABLE_ORDER_SIMULATOR=true` in your shell or local `backend/.env` (never commit `.env`).

### Budget Visibility (Non-Blocking)

- `CartResponse` (vs. `subtotal`) and `CheckoutPreviewResponse` (vs. `total_amount`) return `exceeds_budget: bool` and `budget_remaining: float | null` computed from stored `user_profiles.budget` using `Decimal`. Exceeding budget never blocks cart mutations, previews, or order placement.

### Key Safety Guardrails

- **Price-drift protection:** Any change to dish prices, quantities, dish availability, restaurant status, or allergens between preview and placement triggers a `409 Conflict` requiring a fresh preview.
- **High-value confirmation (`total_amount > 2000.00`):** Exact `₹2,000.00` does **not** trigger extra confirmation. Totals strictly above `₹2,000.00` require the preview-bound HMAC-SHA256 `high_value_confirmation_token` issued by `POST /api/checkout/preview`. Client-supplied booleans (`high_value_confirmed: true`) are rejected with `422`. Missing/invalid high-value confirmation returns `409` and **rolls back** the preview claim (`consumed_at` reverts to `NULL`).
- **One-time preview consumption:** Atomic conditional `UPDATE ... WHERE consumed_at IS NULL AND expires_at > :now RETURNING *` guarantees concurrent replays produce exactly one order.
- **ETA defaults (MVP):** `max(prep_minutes) + travel_minutes` (parallel prep interpretation); Haversine distance with configurable `eta_road_factor`/`eta_avg_speed_kmh`/`eta_handoff_minutes` when coordinates exist (`eta_source: "haversine"`), or deterministic `eta_default_travel_minutes = 15` fallback otherwise (`eta_source: "default_travel_time"`).
- **Fees & taxes (MVP defaults):** `delivery_fee_inr = "0.00"`, `tax_rate = "0.00"` (configurable in `app.core.config.Settings`).

---

## 7. Structured Domain Exceptions (`app/core/exceptions.py`)

All 15 service-layer exceptions inherit from `DomainError` alongside their original stdlib base (`LookupError`, `ValueError`, `PermissionError`), carrying:
- `message`: human-readable message (preserved for REST `{"detail": "..."}` compatibility).
- `code`: stable uppercase identifier matching `^[A-Z][A-Z0-9_]*$`.
- `details`: optional JSON-serializable dict (never contains secrets, tokens, or hashes).
- `to_dict()`: returns `{"code": ..., "message": ..., "details": ...}` for structured callers.

| Domain | Error Codes |
| --- | --- |
| Auth | `AUTHENTICATION_FAILED`, `TOKEN_EXPIRED`, `TOKEN_REVOKED` *(REST still returns generic `401` to avoid leaking token state)* |
| Profiles | `PROFILE_NOT_FOUND`, `PROFILE_ACCESS_DENIED`, `PROFILE_CONFLICT`, `UNKNOWN_ALLERGEN` |
| Catalog | `RESTAURANT_NOT_FOUND`, `DISH_NOT_FOUND` |
| Cart | `CART_ITEM_NOT_FOUND`, `CART_CONFLICT`, `CROSS_RESTAURANT_CART`, `RESTAURANT_CLOSED`, `RESTAURANT_INACTIVE`, `CART_VERSION_CONFLICT`, `QUANTITY_LIMIT_EXCEEDED`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION` |
| Orders | `ORDER_NOT_FOUND`, `EMPTY_CART`, `PREVIEW_NOT_FOUND`, `PREVIEW_EXPIRED`, `PREVIEW_ALREADY_USED`, `PRICE_DRIFT`, `ORDER_CONFLICT`, `INVALID_ORDER_TRANSITION`, `HIGH_VALUE_CONFIRMATION_REQUIRED`, `ORDER_RESTAURANT_UNAVAILABLE`, `ORDER_DISH_UNAVAILABLE`, `SIMULATOR_DISABLED`, `SIMULATOR_ACCESS_DENIED` |

Future MCP tools and LangGraph nodes should branch strictly on `exc.code` (never by parsing English error messages).

### Caller Identity & Ownership Contract (Phase 4.4.2)

- **User-facing service functions require explicit caller identity:**
  - `profile_service.get_profile(..., actor_user_id=...)` and `update_profile(..., actor_user_id=...)` (mandatory keyword-only `UUID`).
  - `order_service.advance_order_status(..., user_id=...)` (mandatory keyword-only `UUID`).
  - `order_service.simulate_next_order_status(..., actor=...)` (mandatory `AuthenticatedUser`; enforces `enable_order_simulator`, `is_eval_user == True`, `role == "eval_user"`, and `actor.user_id` ownership directly inside the service).
  - All `cart_service.*`, `order_service.*` (`create_preview`, `place_order`, `list_orders`, `get_order`, `track_order`, `cancel_order`), and `auth_service.revoke_current_token` operations require explicit caller identity.
- **Internal-only functions:** `profile_service.internal_get_profile()` and `order_service.internal_advance_order_status()` bypass user ownership checks and are strictly reserved for trusted backend system workers — **never** expose them to REST routes, MCP tools, or agent nodes.
- **MCP / LangGraph guidance:** Always propagate verified caller identity from the authenticated request/session context. Never trust an LLM- or client-supplied `user_id` as authorization evidence.

---

## 8. Remote MCP Endpoint (Phases 5.1–5.3)

| Method & Path | Auth | Protocol | Description |
| --- | --- | --- | --- |
| `POST /mcp`, `GET /mcp`, `DELETE /mcp` | Bearer | MCP Streamable HTTP (`mcp==2.4.1`) | Authenticated remote MCP endpoint (`serverInfo.name: "twiggy-genie"`). Supports `initialize`, capability negotiation, `tools/list`, `tools/call`, `resources/list`, `prompts/list`, and stateful session lifecycle (`Mcp-Session-Id`). Registers all **eight** commerce tools below. |

### Registered MCP Tools (Phases 5.2–5.3)

All eight tools require an authenticated MCP session (fail closed with `AUTHENTICATION_FAILED` if context is absent), reuse existing `app/services/` methods directly, expose typed JSON `inputSchema` and `outputSchema` (`structured_content`), never accept `user_id` or fake confirmation booleans, and return `ToolError` JSON payloads `{"code", "message", "details"}` on expected domain failures (never leaking SQLAlchemy errors or tracebacks).

| Tool Name | Service Reused | Annotations (`read_only` / `destructive` / `idempotent`) | Key Inputs | Structured Output |
| --- | --- | --- | --- | --- |
| `search_restaurants` | `restaurant_service.list_restaurants` | `true` / `false` / `true` | `city?`, `cuisine?`, `is_open?`, `min_rating?` (`0–5`), `price_band?` (`1–4`), `q?`, `sort_by`, `sort_order`, `limit` (`1–100`), `offset` | `RestaurantListResponse` |
| `get_menu` | `dish_service.get_restaurant_menu` | `true` / `false` / `true` | `restaurant_id`, `veg_type?`, `jain_friendly?`, `min_spice?`/`max_spice?` (`0–5`), `exclude_allergen?`, `min_price?`/`max_price?`, `q?`, `sort_by`, `sort_order`, `limit`, `offset` | `MenuListResponse` |
| `view_cart` | `cart_service.get_cart` | `true` / `false` / `true` | None | `CartResponse` |
| `track_order` | `order_service.track_order` | `true` / `false` / `true` | `order_id` (`UUID`) | `OrderTrackingResponse` |
| `add_to_cart` | `cart_service.add_item` | `false` / `false` / `false` | `dish_id`, `quantity` (`1–100`), `expected_version?` (`>=1`) | `CartResponse` |
| `preview_order` | `order_service.create_preview` | `false` / `false` / `false` | `delivery_address?` (one-time override) | `CheckoutPreviewResponse` |
| `place_order` | `order_service.place_order` | `false` / `true` / `false` | `preview_id` (`UUID`), `confirmation_token`, `high_value_confirmation_token?` | `OrderResponse` |
| `cancel_order` | `order_service.cancel_order` | `false` / `true` / `true` | `order_id` (`UUID`), `reason?` | `OrderResponse` |

- **Public catalog vs. user-specific data:** On REST, `/api/restaurants` and `/api/restaurants/{id}/menu` are public; on MCP (`/mcp`), **all eight tools** require a valid bearer token under the Phase 5.1 authentication policy. All user-scoped tools derive caller identity strictly from `ctx.user_id` and enforce ownership (`ORDER_NOT_FOUND` / `PREVIEW_NOT_FOUND` on cross-user IDs).
- **High-value confirmation limitation (Phase 6 responsibility):** `place_order` requires the preview-bound HMAC-SHA256 `high_value_confirmation_token` strictly when `total_amount > 2000.00 INR` (exact `2000.00` passes without it). Client/LLM-supplied booleans such as `user_confirmed=true` are not accepted. Failed validation rolls back the preview claim (`consumed_at` stays `NULL`). Enforcing a separate human confirmation turn before supplying `high_value_confirmation_token` belongs to the trusted Phase 6 LangGraph/agent layer.
- **Jain vs. allergen note:** `jain_friendly=true` does **not** imply allergen-free; pass `exclude_allergen` explicitly when needed. Unknown allergen codes fail with `UNKNOWN_ALLERGEN`.
- **Error codes:** Preserves all `DomainError` codes (`AUTHENTICATION_FAILED`, `RESTAURANT_NOT_FOUND`, `DISH_NOT_FOUND`, `UNKNOWN_ALLERGEN`, `RESTAURANT_CLOSED`, `RESTAURANT_INACTIVE`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION`, `CROSS_RESTAURANT_CART`, `QUANTITY_LIMIT_EXCEEDED`, `CART_VERSION_CONFLICT`, `EMPTY_CART`, `ORDER_RESTAURANT_UNAVAILABLE`, `ORDER_DISH_UNAVAILABLE`, `PREVIEW_NOT_FOUND`, `PREVIEW_EXPIRED`, `PREVIEW_ALREADY_USED`, `PRICE_DRIFT`, `HIGH_VALUE_CONFIRMATION_REQUIRED`, `ORDER_NOT_FOUND`, `INVALID_ORDER_TRANSITION`), maps service `ValueError` bounds/blank checks to `INVALID_ARGUMENT`, and maps DB outages to `DATABASE_UNAVAILABLE`. Unexpected internal exceptions propagate as generic `UnexpectedToolError` with server-side logging only.

- **Authentication:** Requires the exact same `Authorization: Bearer <token>` header validated via `auth_service.authenticate_bearer_token()`. Missing, malformed, duplicated, invalid, expired, revoked, or inactive-user tokens return `401` with `WWW-Authenticate: Bearer` and a generic JSON error (`{"error": "invalid_token", "error_description": "Invalid or expired authentication token."}`).
- **Cross-user session isolation:** Stateful `Mcp-Session-Id` values are bound to the `(token_id, user_id)` principal that created them; reusing another user's session ID returns `404 Session not found`.
- **No redirect:** Mounted directly at `/mcp` via Starlette `Route` so clients never receive a `307` redirect to `/mcp/`.
- **DNS rebinding protection:** Loopback hosts (`127.0.0.1:*`, `localhost:*`, `[::1]:*`) and matching `http://` origins are allowed by default; forged `Host` headers are rejected.
- **REST vs. MCP:** REST serves typed HTTP endpoints (including `POST /api/eval/token` to mint bearer tokens). MCP serves JSON-RPC 2.0 tool/protocol interactions over Streamable HTTP for AI assistants, sharing the exact same auth and backend service layers.