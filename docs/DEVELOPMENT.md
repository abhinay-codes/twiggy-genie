# Twiggy Genie – Development Guide & Conventions

**Status:** Phase 4 – Backend REST APIs, Commerce Workflows, Security Hardening, Order Lifecycle State Machine, and Service-Layer Verification implemented and tested. MCP server, Genie LangGraph agent, Next.js frontend, payment integration, and evaluation framework are not implemented yet.
---

## 1. Windows PowerShell Setup & Runbook (Phase 2.5)

### Prerequisites
- Python 3.12+ (verified on Python 3.13.3)
- Docker Desktop (for local PostgreSQL 16)
- Git

### 1.1 Virtual Environment & Dependency Installation

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 1.2 Environment Configuration (`.env`)

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
Copy-Item .env.example .env
```

Edit `backend/.env` and replace placeholder passwords (never commit `.env`):
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`
- `DATABASE_URL` (must match the PostgreSQL values above)
- `TEST_DATABASE_URL` (must point to a dedicated database whose name ends with `_test`)
- `ENABLE_ORDER_SIMULATOR=true` *(optional local-only flag; defaults to `false`; enables `POST /api/orders/{order_id}/simulate-next` strictly for `eval_user` tokens)*

### 1.3 Start PostgreSQL (Docker Compose)

Run from the **project root**:

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie
docker compose --env-file backend/.env up -d postgres
```

### 1.4 Verify PostgreSQL Health

```powershell
docker compose --env-file backend/.env ps
docker compose --env-file backend/.env exec postgres pg_isready -U twiggy_user -d twiggy_genie
```

Wait until the container status shows `(healthy)`.

Create the dedicated test database once (replace user/name if customized):

```powershell
docker compose --env-file backend/.env exec postgres psql -U twiggy_user -d twiggy_genie -c "CREATE DATABASE twiggy_genie_test;"
```

### 1.5 Run Alembic Migrations

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
.\.venv\Scripts\Activate.ps1
alembic upgrade head
alembic current
```

Optional downgrade/re-upgrade check (**disposable test database only**):

```powershell
alembic -x db_url="$env:TEST_DATABASE_URL" upgrade head
alembic -x db_url="$env:TEST_DATABASE_URL" downgrade base
alembic -x db_url="$env:TEST_DATABASE_URL" upgrade head
```

### 1.6 Seed the Catalog Dataset (Idempotent)

Ensure `dataset/raw/restaurants.json` and `dataset/raw/dishes.json` exist, then run:

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
.\.venv\Scripts\Activate.ps1
python scripts/seed_dataset.py
```

Expected counts for the v1 dataset: `120` restaurants, `3,000` dishes, `7` allergens, `0` orphan dishes, `25` dishes per restaurant. Re-running is safe (idempotent upserts; never deletes transactional data).

### 1.7 Run Pytest

Set `TEST_DATABASE_URL` in your shell or `backend/.env` (database name **must** end with `_test`), then run:

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
.\.venv\Scripts\Activate.ps1
pytest
```

To run only non-DB unit/metadata tests:

```powershell
pytest -m "not db"
```

### 1.8 Start FastAPI

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### 1.9 Test `/health` and `/ready`

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
```

`/ready` returns HTTP `200` with `{"status":"ready","database":"ok"}` when PostgreSQL responds to `SELECT 1`, or HTTP `503` with `{"status":"not_ready","database":"unavailable"}` otherwise.

### 1.10 Stop PostgreSQL

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie
docker compose --env-file backend/.env down
```

*(Data persists in the named Docker volume `twiggy-genie-postgres-data`. Do not pass `-v` unless you intentionally want to wipe the database.)*

### 1.11 Troubleshooting

- **`POSTGRES_PASSWORD must be set`:** Always pass `--env-file backend/.env` to `docker compose`.
- **Docker daemon pipe error:** Launch Docker Desktop and wait until it reports *Engine running*.
- **Port `5432` already in use:** Stop the conflicting local PostgreSQL service or set `POSTGRES_PORT=5433` in `backend/.env` and update `DATABASE_URL` / `TEST_DATABASE_URL`.
- **`alembic` cannot connect:** Confirm `DATABASE_URL` in `backend/.env` matches `POSTGRES_*` and PostgreSQL is healthy.
- **`TEST_DATABASE_URL` rejected by tests:** Safety guard requires the test DB name to end with `_test`.
- **Execution policy blocks `Activate.ps1`:** Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once in PowerShell.

---

## 2. Git Workflow

- Default branch is `main`.
- Keep `main` clean and reviewable; develop features on focused branches (`feat/...`, `fix/...`, `docs/...`, `chore/...`).
- Review all changes (`git status` and `git diff`) before committing.
- Never commit `.env`, credentials, or unapproved raw dataset files (`dataset/raw/`).
- Do not push remotely without explicit approval.

## 3. Commit Message Conventions

Use Conventional Commits: `<type>(<scope>): <short summary>`

Common types: `feat`, `fix`, `docs`, `chore`, `refactor`, `test`.

## 4. Testing Expectations

- Backend tests live in `backend/tests/` and run with **Pytest**.
- Keep database tests strictly isolated to a dedicated `*_test` database.
- Verify constraints, seeding idempotency, and API probes with real PostgreSQL whenever available.
- Evaluation scenarios and runners belong under `evals/` in future phases.

## 5. Environment Variable Management

- Keep `backend/.env.example` tracked with placeholders only.
- Keep `backend/.env` gitignored.
- Load settings centrally through `app.core.config.Settings`.

## 6. Phase-by-Phase Development

- Complete only the scope of the active phase.
- Update documentation as real modules are added.
## 7. Domain Exception Conventions

- Raise service errors inheriting from `app.core.exceptions.DomainError` with a specific uppercase `code` and JSON-serializable `details` (never include plaintext tokens, passwords, or hashes).
- Keep REST routers translating domain exceptions into HTTP responses without altering existing status codes or exposing stack traces.
- Future MCP tools and LangGraph nodes should inspect `exc.code` and `exc.details` rather than parsing exception strings.

## 8. Caller Identity & Authorization Rules

- **User-facing service APIs must require explicit caller identity** (`actor_user_id`, `user_id`, or `AuthenticatedUser`) with no optional `None` defaults.
- **Internal-only bypasses must be prefixed `internal_`** (`internal_get_profile`, `internal_advance_order_status`) and never called from REST handlers, MCP tools, or agent nodes on behalf of a user.
- **MCP & LangGraph:** Derive caller identity strictly from the verified bearer token / session context. Never pass an agent-generated or untrusted `user_id` as proof of authorization.

## 9. Shared Utility Locations & Conventions

- **`backend/app/core/utils.py`** (must never import services, repositories, APIs, or web frameworks):
  - `to_utc(dt)` — Normalize aware/naive datetimes to UTC (`None` passes through).
  - `quantize_money(value)` — Quantize `Decimal` to 2 decimal places with `ROUND_HALF_UP`.
  - `normalize_optional_text(value)` — Strip whitespace and convert blank strings to `None`.
- **`backend/app/repositories/common.py`** (may import ORM models; must never import services, APIs, or web frameworks):
  - `escape_like_pattern(term)` — Escape `\`, `%`, and `_` for literal SQL `LIKE`/`ILIKE` queries.
  - `load_dish_allergens_map(session, dish_ids)` — Batch-load sorted canonical allergen codes in one query (no N+1).
  - `get_valid_allergen_codes(session, codes)` — Validate allergen codes against the canonical `allergens` table (reused by both `profile_service` and `dish_service.get_restaurant_menu()`, which raises `UnknownAllergenError` / `400` on unknown `exclude_allergen` values).
- Reuse these canonical modules rather than redefining helpers locally.

## 10. Authentication Transaction & Throttling Semantics

- `TOKEN_LAST_USED_THROTTLE = timedelta(minutes=5)` in `app/services/auth_service.py`.
- Bearer token validation (`hash`, `revoked_at`, `expires_at`, `user.is_active`) runs fresh against PostgreSQL on **every** request using `populate_existing=True` (never trusts stale ORM cache; never extends `expires_at`).
- `last_used_at` is updated **only** when `NULL` or `>= 5 minutes` stale, via an atomic conditional `UPDATE` checking `revoked_at IS NULL AND expires_at > used_at`.
- Requests inside the throttle window perform **zero** writes, flushes, or commits.
- When a throttled update is due and the caller session already has pending ORM work (`new`/`dirty`/`deleted`) or `commit_on_touch=False`, the update runs in a savepoint (`begin_nested()`) without committing the caller's unrelated work.
- Concurrent authentication and revocation are serialized cleanly: if revocation commits first, the conditional `UPDATE` affects 0 rows, fresh re-read detects `revoked_at IS NOT NULL`, and authentication is rejected with `TOKEN_REVOKED`.

## 11. Service Contracts & Calling Services Without FastAPI (Phase 4.4.6)

All services in `backend/app/services/` have **zero FastAPI/Starlette imports** and return typed Pydantic v2 models (or `AuthenticatedUser`). Future MCP tools and LangGraph nodes can invoke them directly with a SQLAlchemy `Session` from `app.core.database.get_session_factory()`:

- **Public read-only (no caller identity required):** `restaurant_service.list_restaurants`, `restaurant_service.get_restaurant_detail`, `dish_service.get_restaurant_menu`, `dish_service.get_dish_detail`.
- **User-scoped (mandatory caller identity):** `profile_service.get_profile/update_profile` (`actor_user_id`), `cart_service.get_cart/add_item/update_item_quantity/remove_item/clear_cart` (`user_id`), `order_service.create_preview/place_order/list_orders/get_order/track_order/cancel_order/advance_order_status` (`user_id`), `order_service.simulate_next_order_status` (`actor: AuthenticatedUser`), `auth_service.revoke_current_token` (`auth_user: AuthenticatedUser`).
- **Internal-only (never expose externally):** `profile_service.internal_get_profile`, `order_service.internal_advance_order_status`.
- **Transaction composition:** Repositories never commit/rollback. Mutation services commit internally as single-use-case transactions, except `profile_service.provision_eval_user_profile` (flush-only for atomic composition inside `auth_service.issue_eval_token`) and `auth_service.authenticate_bearer_token` (zero writes inside the 5-min throttle window; savepoint-isolated when caller has pending ORM work or `commit_on_touch=False`).
- **Concurrent brand-new cart creation:** Two simultaneous first-ever `add_item()` calls for a user with no active cart serialize against PostgreSQL partial unique index `uq_carts_one_active_per_user`; exactly one succeeds and the other cleanly rolls back and raises retryable `CartConflictError` (`CART_CONFLICT`).
- **Remaining limitations:** `issue_eval_token`/`create_profile`/`update_profile` accept Pydantic request schemas (while other services take keyword args); `POST /api/profiles` remains unauthenticated for compatibility; `high_value_confirmation_token` is statelessly preview-bound (MCP/agent layers must enforce a separate user confirmation turn).