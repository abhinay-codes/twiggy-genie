# Twiggy Genie – REST API Reference

**Status:** Backend implemented through Phase 8.7 (REST APIs, Argon2id customer auth & token-scope enforcement, account lifecycle endpoints, remote MCP server `/mcp` with 8 tools, authenticated non-streaming `POST /api/chat`, per-conversation turn serialization, per-turn timeout, observability/metrics/`X-Request-ID`, Phase 8.2 security/concurrency hardening, and Phase 8.3 deployment foundation). **Live PostgreSQL verification of migration `0007_catalog_lower_indexes`, live Gemini API evaluation, optional Redis deployment wiring, and real production deployment remain pending.**

All APIs follow the layered architecture: `API (app/api/) → Service (app/services/) → Repository (app/repositories/) → SQLAlchemy Models (app/models/)`. Services are HTTP-agnostic and will be reused by future MCP tools and the Genie agent.

## Conventions

- **Authentication:** Protected endpoints require `Authorization: Bearer <token>`. Missing, malformed, invalid, expired, revoked, or inactive-user tokens return `401 Unauthorized` with `WWW-Authenticate: Bearer`. Every request validates freshly against PostgreSQL (no auth caching; `expires_at` is never extended); `last_used_at` updates are throttled to once per 5 minutes (`TOKEN_LAST_USED_THROTTLE`) via an atomic conditional `UPDATE`.
- **Money & Numbers:** Internal monetary arithmetic uses `Decimal` (`ROUND_HALF_UP` to `0.01`). Responses serialize monetary values, coordinates, and ratings as JSON numbers (`currency: "INR"`).
- **Timestamps:** All response timestamps are normalized to UTC (ISO 8601 `Z`).
- **Strict Request Bodies:** Mutation schemas enforce `extra="forbid"`, rejecting unknown or privileged fields (e.g., `user_id`, `role`, `price`, `total_amount`, `high_value_confirmed`) with `422 Unprocessable Entity`.
- **Error Responses:** Standard REST routes return `{"detail": "..."}` (`400`, `401`, `403`, `404`, `409`, `413`, `422`, `429`, `502`, `503`); unhandled `DomainError` exceptions return structured `{"detail": "...", "code": "...", "details": {...}}`. Rate-limit (`429`) and oversized-body (`413`) responses also include `code`.
- **Edge Security Headers:** All HTTP responses include `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `X-Frame-Options: DENY`. Sensitive paths (`/api/eval/token`, `/api/auth/`, `/api/profiles`, `/api/cart`, `/api/checkout/`, `/api/orders`, `/api/chat`, `/mcp`) also set `Cache-Control: no-store` and `Pragma: no-cache`. HSTS is emitted **only** at the TLS-terminating reverse proxy (`deploy/Caddyfile`), never on local plain HTTP.
- **Correlation IDs & Structured Logging:** Middleware validates inbound `X-Request-ID` (generating a safe ID if missing or invalid), echoes `X-Request-ID` on every response (including unhandled `500`s), exposes it via CORS, and propagates it to outbound MCP client requests. Logging supports `LOG_FORMAT=json|text` and `LOG_LEVEL`, redacting secrets, tokens, cookies, DSNs, emails, and exception tracebacks.
- **CORS & Request Limits:** Cross-origin requests are denied by default unless explicit `CORS_ALLOWED_ORIGINS` are configured (`CORS_ALLOW_CREDENTIALS=true` cannot be combined with `*`). Request bodies larger than `MAX_REQUEST_BODY_BYTES` (default `1048576` / 1 MiB) return `413 REQUEST_TOO_LARGE` for both `Content-Length` and chunked bodies.
- **Rate Limiting:** Per-process sliding-window rate limiting (`RATE_LIMIT_BACKEND=memory`, default) or optional shared atomic Redis Lua rate limiting (`RATE_LIMIT_BACKEND=redis`, deferred to distributed deployment; `redis` client package is not pinned in `backend/requirements.txt`) protects `POST /api/eval/token`, `POST /api/profiles`, `POST /api/auth/revoke`, `POST /api/chat`, `POST /api/checkout/preview`, `POST /api/orders`, `POST /api/orders/{id}/cancel`, and `POST /api/orders/{id}/simulate-next`. Exceeded limits return `429 RATE_LIMITED` with `Retry-After`. When `RATE_LIMIT_REQUIRE_DISTRIBUTED=true` or `RATE_LIMIT_BACKEND=redis`, backend failures fail closed with `503 RATE_LIMIT_UNAVAILABLE`.

---

## 1. System & Health

| Method & Path | Auth | Response | Description |
| --- | --- | --- | --- |
| `GET /health` | None | `200` | Application liveness probe (`status`, `service`, `environment`). |
| `GET /ready` | None | `200` / `503` | Database (and optional Redis rate-limiter) readiness probe without leaking secrets/traces. |
| `GET /metrics` | None *(env-gated)* | `200` / `404` | Bounded-cardinality Prometheus text metrics when `metrics_endpoint_enabled` is true (defaults on in `development`/`testing`; returns `404` in `staging`/`production` unless `METRICS_ENABLED=true`). |

---

## 2. Authentication & Tokens

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `POST /api/auth/register` | None | `201` | Registers a customer account (`role: "customer"`, Argon2id hash via `pwdlib[argon2]`), creates its profile/allergens atomically, and issues a 24-hour `api`-scoped opaque bearer token once (`409` on duplicate case-insensitive email; `400` on invalid allergens/bounds; `422` on forbidden/extra fields). |
| `POST /api/auth/login` | None | `200` | Verifies email + password against Argon2id (with timing equalization for unknown emails; rejects inactive and `eval_user` accounts) and returns a fresh 24-hour `api`-scoped bearer token (`401` generic `"Invalid email or password."`). |
| `POST /api/auth/change-password` | Bearer (`api`) | `200` | Verifies `current_password`, rejects reusing the same password (`400`), updates Argon2id hash atomically, revokes all *other* active `api` tokens, and keeps the caller's current `api` token valid (`401 INVALID_CURRENT_PASSWORD` on wrong current password, `403` on non-`api` scope). |
| `POST /api/auth/logout-all` | Bearer (`api`) | `200` | Atomically revokes **all** active `api`-scoped tokens owned by the caller (`status: "revoked"`, `revoked_count`; `403` on non-`api` scope). |
| `POST /api/auth/revoke` | Bearer (`api`, `eval`, `mcp`) | `200` | Atomically revokes the caller's currently active bearer token (`status: "revoked"`). Concurrent revocations serialize via row locking (`FOR UPDATE`). |
| `POST /api/eval/token` | None *(env-gated)* | `201` | Provisions an `eval_user` + profile and returns a fresh opaque bearer token **once** under both `token` (exact challenge contract) and `access_token` (compatibility alias) with `token_type: "bearer"`, `token_scope: "eval"`, **TTL: 24 hours**. Only the SHA-256 hex hash is persisted. **Fails closed (`403`) in `staging`/`production` unless `ENABLE_EVAL_TOKEN_ENDPOINT=true`.** |

### Token Scope Matrix

| Endpoint / Surface | Allowed Scopes | Notes |
| --- | --- | --- |
| `POST /api/auth/logout-all`, `POST /api/auth/change-password` | `api` | Customer-account management only (`eval`/`mcp` return `403`). |
| `POST /api/auth/revoke` | `api`, `eval`, `mcp` | Any valid bearer token may revoke itself. |
| Profiles, Cart, Checkout, Orders, `POST /api/chat` | `api`, `eval` | For `api` callers, `POST /api/chat` mints and immediately revokes an ephemeral 2-minute `mcp`-scoped delegation token for the turn. |
| `POST /api/orders/{order_id}/simulate-next` | `eval` (`is_eval_user=true`, `role="eval_user"`) | Also requires `ENABLE_ORDER_SIMULATOR=true`. |
| Remote MCP (`/mcp`) | `mcp`, `eval` | Direct `api` tokens are rejected with `403` (`insufficient_scope`). |

### Auth & Authorization Error Codes

- `401 Unauthorized` (`WWW-Authenticate: Bearer`): missing, malformed, duplicate `Authorization` header, invalid/unknown token, expired token (`TOKEN_EXPIRED`), revoked token (`TOKEN_REVOKED`), inactive user, invalid login credentials, or wrong `current_password`.
- `403 Forbidden` (`WWW-Authenticate: Bearer error="insufficient_scope"`): valid token lacking required `token_scope`, cross-user profile access, or disabled env-gated endpoints/simulator.
- `409 Conflict`: duplicate registration email (`ACCOUNT_CONFLICT`), expired conversation, or concurrent turn on the same conversation (`CONVERSATION_BUSY`).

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
| `POST /api/profiles` | None *(env-gated compatibility)* | `201` | Creates an `eval_user` account and profile (same fields as eval token + optional `email`). **Fails closed (`403`) in `staging`/`production` unless `ENABLE_LEGACY_PROFILE_CREATE=true`.** |
| `GET /api/profiles/{user_id}` | Bearer (owner) | `200` | Returns caller's profile (`403` if accessing another user's `user_id`). |
| `PUT /api/profiles/{user_id}` | Bearer (owner) | `200` | Updates caller's `diet`, `allergens`, `city`, `budget`, and delivery info (`403` if mismatch). |

> **Note:** Customer account registration, login, password change, and bulk revocation are available via `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/change-password`, and `POST /api/auth/logout-all`. Email verification is not yet implemented; registered emails should not be treated as verified identities. `POST /api/profiles` remains env-gated for Phase 3.3 compatibility.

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
- **High-value confirmation (`total_amount > 2000.00`):** Exact `₹2,000.00` does **not** trigger extra confirmation. Totals strictly above `₹2,000.00` require the preview-bound HMAC-SHA256 `high_value_confirmation_token` issued by `POST /api/checkout/preview`. Signing uses `HIGH_VALUE_HMAC_SECRET` (minimum 32 chars) with optional `HIGH_VALUE_HMAC_PREVIOUS_SECRET` for zero-downtime key rotation; `staging`/`production` fail closed if unset. Client-supplied booleans (`high_value_confirmed: true`) are rejected with `422`. Missing/invalid high-value confirmation returns `409` and **rolls back** the preview claim (`consumed_at` reverts to `NULL`).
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
- **DNS rebinding protection (`MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS`):** Loopback hosts (`127.0.0.1:*`, `localhost:*`, `[::1]:*`) and matching `http://` origins are allowed by default; forged `Host`/`Origin` headers are rejected. Bare `*` / `*:*` wildcards are rejected by configuration validation.
- **Stateful vs. stateless mode (`MCP_STATELESS_HTTP`):** Default `false` maintains in-memory `Mcp-Session-Id` state per worker (requires single worker or sticky routing). Set `MCP_STATELESS_HTTP=true` for multi-worker / multi-replica deployments behind a load balancer.
- **REST vs. MCP:** REST serves typed HTTP endpoints (including env-gated `POST /api/eval/token` to mint bearer tokens). MCP serves JSON-RPC 2.0 tool/protocol interactions over Streamable HTTP for AI assistants, sharing the exact same auth and backend service layers.

---

## 9. Conversational Discovery, Cart, Preview, Order Placement, Tracking & Cancellation Endpoint (Phases 6.4–6.6 + Batch 1)

| Method & Path | Auth | Success | Description |
| --- | --- | --- | --- |
| `POST /api/chat` | Bearer (`api`, `eval`) | `200` | Non-streaming multi-turn conversational restaurant discovery, menu discovery, cart management (`view_cart`, `add_to_cart`, quantity increases), checkout preview (`preview_order`), explicit separate-turn confirmation/rejection, order placement (`place_order`), order tracking (`track_order`), and confirmed order cancellation (`cancel_order`) via LangGraph, Gemini structured intent extraction, and MCP. Accepts `{message, conversation_id?}` (`extra="forbid"`; never accepts `user_id` or consent booleans). Returns `{conversation_id, response, workflow_status, intent, needs_clarification, selected_restaurant, restaurants, dishes, cart, checkout_preview, pending_confirmation, order}`. |

- **Ownership & auth:** Missing/invalid tokens return `401`. Accessing another user's `conversation_id` returns `404`; expired conversations return `409`.
- **Same-conversation concurrency & timeout:** Each `conversation_id` is serialized via lease columns (`active_turn_token`, `active_turn_expires_at`) on `agent_conversations` without holding pooled DB connections across `graph.ainvoke()`. Concurrent requests for the same conversation fail fast with `409 CONVERSATION_BUSY` while different conversations proceed independently. Turns exceeding `AGENT_TURN_TIMEOUT_SECONDS` (default `45s`) abort cleanly with `504 CHAT_TIMEOUT`, releasing the turn lease and revoking any ephemeral `mcp` token.
- **DB session & async safety (Phase 8.2):** Auth and initial profile/conversation DB sessions close **before** `graph.ainvoke()` executes; sync vault and reconciliation DB work runs offloaded via `anyio.to_thread.run_sync`. Exit-boundary `validate_agent_state()` verifies no forbidden secret keys escape into state or checkpoints.
- **Confirmation & high-value orders:** Preview never places an order. Orders require an explicit affirmative reply in a separate subsequent turn (evaluated deterministically against the raw user message, never an LLM boolean). Totals strictly above `₹2,000.00` include an explicit high-value warning; exact `₹2,000.00` does not. A single explicit reply after the warning satisfies both ordinary and high-value confirmation.
- **Order tracking & confirmed cancellation:** Users may track placed orders (`track_order`) and request cancellation (`cancel_order`). Cancellation first verifies ownership and eligibility via `track_order`, enters `workflow_status="awaiting_cancel_confirm"`, requires an explicit separate-turn confirmation before calling MCP `cancel_order` once (zero automatic retries), and revalidates eligibility immediately before cancelling.
- **Ambiguous write safety:** Failed `place_order` transport calls never retry automatically; the server reconciles read-only against `orders(preview_id, user_id)` and keeps unreconciled attempts blocked (`workflow_status="awaiting_reconciliation"`).
- **Errors:** Provider/config/MCP connectivity errors return sanitized `503` responses; malformed model output degrades to a safe clarification reply; unexpected MCP tool failures return sanitized `502` responses without exposing internal hosts, URLs, or secrets.
- **Scope note:** Non-streaming only. Removing items or decreasing quantities is not exposed by the current 8-tool MCP contract (use REST `PUT`/`DELETE /api/cart/items/{id}`).

---

## 10. Environment Distinction & Deployment Reference

| Setting | Development (`APP_ENV=development`) | Testing (`APP_ENV=testing`) | Production (`APP_ENV=production`) |
| --- | --- | --- | --- |
| `ENABLE_EVAL_TOKEN_ENDPOINT` | Enabled unless set `false` | Opt-in in `conftest.py` (`true`) | **Disabled (`403`)** unless explicitly `true` |
| `ENABLE_LEGACY_PROFILE_CREATE` | Enabled unless set `false` | Opt-in in `conftest.py` (`true`) | **Disabled (`403`)** unless explicitly `true` |
| `ENABLE_ORDER_SIMULATOR` | `false` default | `false` default | **Must remain `false`** |
| `MCP_STATELESS_HTTP` | `false` default | `false` default | Recommended `true` for multi-replica |
| `RATE_LIMIT_BACKEND` | `memory` (per-process) | `memory` (per-process) | `redis` + `RATE_LIMIT_REQUIRE_DISTRIBUTED=true` for multi-replica *(optional `redis` client deferred to deployment)* |
| `METRICS_ENABLED` | `true` default | `true` default | **`false` (`404`)** unless explicitly `true` |
| `LOG_FORMAT` / `LOG_LEVEL` | `json` / `INFO` default | `json` / `INFO` default | `json` / `INFO` |
| `HIGH_VALUE_HMAC_SECRET` | Optional legacy fallback | Optional legacy fallback | **Required** (min 32 chars; supports `HIGH_VALUE_HMAC_PREVIOUS_SECRET` rotation) |
| `DEBUG` | `false` (default) / `true` local | `false` | **Must remain `false`** |

See [docs/DEPLOYMENT.md](DEPLOYMENT.md) for container builds, `docker-compose.prod.yml`, Caddy TLS/HSTS proxy setup, Alembic migrations (`0001`–`0007`), `TEST_MIGRATION_DATABASE_URL`, maintenance/smoke scripts, rollback, and backup/restore guidance.