# Twiggy Genie – Development Guide & Conventions

**Status:** Phase 8.3 – Backend REST APIs, Commerce Workflows, Security & Concurrency Hardening, Order Lifecycle State Machine, Remote MCP Server (`/mcp`, all 8 tools), LangGraph agent (`POST /api/chat`), Evaluation Framework, Dockerfile, production Compose profile, Caddy TLS proxy template, optional Redis rate limiter, and GitHub Actions CI workflow implemented. **Live Gemini API evaluation and real production deployment remain deferred.**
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

## 12. Remote MCP Server Foundation (Phase 5.1)

Twiggy Genie exposes a remote **Streamable HTTP** Model Context Protocol (MCP) server mounted directly inside the FastAPI application at **`/mcp`** (no trailing-slash redirect).

### 12.1 SDK & Architecture

- **SDK:** Official Python MCP SDK `mcp==2.4.1` (v2 API: `mcp.server.MCPServer`), pinned in `backend/requirements.txt`.
- **Modules (`backend/app/mcp/`):**
  - `context.py` — Immutable request-scoped `MCPRequestContext` stored strictly in a `contextvars.ContextVar` (reset in `finally`; fails closed when absent). Never stores global mutable user state or open SQLAlchemy `Session` instances.
  - `auth.py` — `MCPBearerAuthMiddleware` (pure ASGI) authenticating every HTTP request to `/mcp` **before** it reaches the MCP transport by reusing `app.services.auth_service.authenticate_bearer_token()`.
  - `server.py` — `create_mcp_server()` and `create_mcp_runtime()` configuring `MCPServer` (`name="twiggy-genie"`), stateful Streamable HTTP transport (`stateless_http=False`), and localhost DNS-rebinding protection (`TransportSecuritySettings`).
- **Tools status:** **Phase 5.3** completes all **eight** commerce MCP tools under `backend/app/mcp/tools/` (`common.py`, `restaurants.py`, `menu.py`, `cart.py`, `orders.py`):
  - **Read tools (Phase 5.2):** `search_restaurants`, `get_menu`, `view_cart`, `track_order` (`read_only_hint=True`, `destructive_hint=False`, `idempotent_hint=True`).
  - **Write tools (Phase 5.3):** `add_to_cart` (`destructive=False, idempotent=False`), `preview_order` (`destructive=False, idempotent=False`), `place_order` (`destructive=True, idempotent=False`), and `cancel_order` (`destructive=True, idempotent=True`).
  - All eight reuse `app/services/` directly (zero direct repository calls, zero duplicated business logic), expose typed JSON `inputSchema` / `outputSchema` (`structured_content`), never accept `user_id` or fake confirmation booleans, fail closed if `MCPRequestContext` is absent, and surface expected `DomainError` failures as structured `ToolError` JSON (`{"code", "message", "details"}`).
  - **High-value confirmation note:** `place_order` validates the preview-bound HMAC-SHA256 `high_value_confirmation_token` strictly for orders `> 2000.00 INR` (exact `2000.00` passes without it). Enforcing a separate user confirmation turn before supplying that token is the Phase 6 LangGraph/agent orchestration layer's responsibility; the MCP tool never treats an LLM-supplied boolean as consent and rolls back preview consumption on validation failure.

### 12.2 Authentication, Isolation & Session Lifecycle

- **Bearer token reuse:** Missing, malformed, duplicated, invalid, expired, revoked, or inactive-user tokens return HTTP `401` with `WWW-Authenticate: Bearer` and a generic error body. Plaintext tokens are never logged and `AccessToken.token` is set to `""` immediately after verification.
- **Session ownership:** The SDK receives `client_id="twiggy-token:<token_id>"` and `subject="<user_id>"`, so stateful MCP sessions (`Mcp-Session-Id`) are bound to the exact `(token_id, user_id)` principal. Another user attempting to reuse a session ID receives `404 Session not found`.
- **Per-call DB session lifecycle:** `make_db_session_provider()` opens a short-lived SQLAlchemy `Session` around authentication (respecting `app.dependency_overrides[get_db]` in tests), runs the synchronous DB check on a worker thread (`anyio.to_thread.run_sync`), and guarantees `session.close()` in `finally`.
- **FastAPI lifespan:** `create_app()` enters `mcp_runtime.session_manager.run()` inside FastAPI's async `lifespan` handler, creating an isolated runtime per `create_app()` call.

### 12.3 Local Startup & Testing Connectivity

Start FastAPI normally (MCP runs on the same server):

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Verify unauthenticated access is rejected with `401`:

```powershell
curl.exe -i -X POST http://127.0.0.1:8000/mcp -H "Content-Type: application/json" -d "{}"
```

Example MCP client configuration (replace `<YOUR_BEARER_TOKEN>` with a token from `POST /api/eval/token`; never commit real tokens):

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_BEARER_TOKEN>"
      }
    }
  }
}
```

### 12.4 REST vs. MCP

- **REST (`/api/*`)** exposes HTTP CRUD/commerce endpoints for the web app, scripts, and token issuance (`POST /api/eval/token`).
- **MCP (`/mcp`)** exposes a JSON-RPC 2.0 Streamable HTTP protocol endpoint for external AI assistants and MCP clients, delegating to the **exact same** `app/services/` layer and bearer-token infrastructure.

### 12.5 Example MCP Tool Call (Python Official Client)

```python
async with ClientSession(read_stream, write_stream) as session:
    await session.initialize()
    restaurants = await session.call_tool("search_restaurants", {"city": "Bengaluru", "limit": 5})
    menu = await session.call_tool("get_menu", {"restaurant_id": "R001", "exclude_allergen": ["peanut"]})
    cart = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
    preview = await session.call_tool("preview_order", {})
    # If total_amount > 2000.00 INR, ask the user to confirm in a separate turn
    # BEFORE passing high_value_confirmation_token to place_order.
    order = await session.call_tool(
        "place_order",
        {
            "preview_id": "<PREVIEW_UUID>",
            "confirmation_token": "<CONFIRMATION_TOKEN>",
        },
    )
    tracking = await session.call_tool("track_order", {"order_id": "<ORDER_UUID>"})
    cancelled = await session.call_tool("cancel_order", {"order_id": "<ORDER_UUID>", "reason": "Changed mind"})
```

All eight tools require a valid `Authorization: Bearer <YOUR_BEARER_TOKEN>` header on `/mcp`. Public discovery data (`search_restaurants`, `get_menu`) is unauthenticated on REST (`/api/*`) but still requires an authenticated MCP session under the Phase 5.1 server policy. User-specific tools (`view_cart`, `add_to_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`) never accept `user_id` as an argument; caller identity is derived strictly from the verified bearer token.

### 12.6 Deployment Note

Default `stateless_http=False` maintains in-memory `Mcp-Session-Id` state per FastAPI worker process (with DNS-rebinding protection restricted to loopback hosts `127.0.0.1:*`, `localhost:*`, `[::1]:*`). Multi-worker or remote deployments must configure explicit allowed hosts/origins and either sticky routing or `stateless_http=True`.

## 13. LangGraph Agent Foundation (Phase 6.2)

Phase 6.2 adds the minimal persistence, state, encryption, and graph skeleton under `backend/app/agent/` without yet implementing Gemini calls, MCP client calls, chat routes, or conversational workflows (Phases 6.3–6.8).

### 13.1 Pinned Dependencies

Added to `backend/requirements.txt` (verified with `pip install --dry-run`; zero upgrades/downgrades to existing pins):
- `langgraph==1.3.6`
- `langchain-core==1.9.7`
- `langgraph-checkpoint-postgres==3.3.0`
- `langchain-google-genai==4.6.1`
- `google-genai==3.12.0`

### 13.2 Directory Layout (`backend/app/agent/`)

- `config.py` — `AgentRuntimeConfig`, `get_agent_config()`, `validate_schema_name()`, `to_psycopg_dsn()`.
- `state.py` — Typed `AgentState` (`messages` with `add_messages` reducer, immutable `user_id`/`conversation_id`, sanitized `user_profile`, transient `current_intent`/`tool_errors`, sanitized commerce snapshots, `workflow_status`), `sanitize_profile_context()`, `validate_agent_state()`, and `FORBIDDEN_STATE_KEYS`.
- `persistence.py` — Conversation ownership CRUD (`agent_conversations`), Fernet encrypted preview secret vault (`agent_pending_previews`) with atomic conditional claim/replay protection, and synchronous `PostgresCheckpointerManager` (`PostgresSaver` in isolated schema `langgraph_checkpoints`).
- `graph.py` — Minimal `StateGraph(AgentState)` skeleton (`START → bootstrap_turn → finalize_turn → END`).
- `__init__.py` — Public package exports.

### 13.3 Configuration Variables

Optional/defaulted settings added to `app.core.config.Settings` (placeholders in `backend/.env.example`):
- `GEMINI_API_KEY` (`SecretStr | None`, unused until Phase 6.4)
- `GEMINI_MODEL` (default `gemini-2.5-flash`)
- `MCP_SERVER_URL` (default `http://127.0.0.1:8000/mcp`)
- `AGENT_LLM_TIMEOUT_SECONDS` (default `20.0`)
- `AGENT_CONVERSATION_TTL_SECONDS` (default `86400`)
- `AGENT_PENDING_PREVIEW_TTL_SECONDS` (default `600`)
- `AGENT_CHECKPOINT_SCHEMA` (default `langgraph_checkpoints`, validated `^[a-z_][a-z0-9_]*$`)
- `AGENT_SECRET_ENCRYPTION_KEY` (dedicated Fernet key; never reuse `GEMINI_API_KEY` or bearer tokens)

### 13.4 Database Migration `0003_agent_foundation`

Creates two new tables without modifying any of the 13 commerce tables:
- `agent_conversations` — Binds `conversation_id` (`thread_id`) strictly to one `user_id` with status checks and expiry.
- `agent_pending_previews` — Stores Fernet-encrypted `confirmation_token` and optional `high_value_confirmation_token` bound to `(user_id, conversation_id, preview_id)` with partial unique index `uq_agent_pending_previews_active_preview` (`WHERE consumed_at IS NULL`).

Apply migrations:

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie\backend
.\.venv\Scripts\Activate.ps1
alembic upgrade head
```

### 13.5 Running Agent Foundation Tests

```powershell
pytest tests/test_agent_foundation.py -v
```

*(Uses `TEST_DATABASE_URL` and an isolated temporary checkpoint schema `langgraph_checkpoints_test`, dropped cleanly in `finally`.)*

## 14. Authenticated MCP Client Integration (Phase 6.3)

[backend/app/agent/mcp_client.py](file:///C:/Users/abhin/Desktop/ACCIO/twiggy-genie/backend/app/agent/mcp_client.py) provides `AuthenticatedMCPClient`, a short-lived, single-user async wrapper over `mcp==2.4.1`'s `streamable_http_client` + `ClientSession` using `httpx2.AsyncClient`.

- **Per-call auth & isolation:** Requires an explicit `bearer_token` (stored as `SecretStr`, never logged, never cached across users, released on exit). Never accepts `user_id` or `user_confirmed`.
- **Session lifecycle:** Enter via `async with AuthenticatedMCPClient(bearer_token=..., mcp_server_url=...) as client:` — initializes `ClientSession`, terminates the session (`DELETE /mcp`), and closes `httpx2.AsyncClient` reliably on success or exception.
- **Discovery:** `discover_tools()` validates the exact 8-tool set and `inputSchema` objects, caching per session only (`force_refresh=True` bypasses).
- **Invocation & error normalization:** `invoke_tool()` enforces explicit tool and parameter allowlists, returns `structured_content` (with JSON text fallback), and normalizes server `ToolError` prefixes/JSON envelopes into typed `MCPToolError(code, message, details, tool_name)` without leaking tracebacks or SQL.
- **Preview secret separation:** `invoke_tool("preview_order")` always strips `confirmation_token` and `high_value_confirmation_token`. Trusted backend callers use `invoke_preview_order()` returning `SanitizedPreviewResult(public_preview, secrets: PreviewSecrets)` where both token fields use `repr=False`.
- **Timeout & retry policy:** Bounded `httpx2` timeouts from `AgentRuntimeConfig`. Read tools retry at most **once** on transient connection failures; write tools **never** retry automatically and raise `AMBIGUOUS_WRITE_FAILURE` (`ambiguous_write=True`) when a transport failure leaves write outcome unknown.
- **Active secret-logging hardening (Phase 6.3.1):** [backend/app/core/logging_security.py](file:///C:/Users/abhin/Desktop/ACCIO/twiggy-genie/backend/app/core/logging_security.py) installs an idempotent `SecretRedactionFilter` on transport loggers and root handlers and clamps raw transport debug loggers (`mcp.client.streamable_http`, `mcp.server.streamable_http`, `sse_starlette*`, `httpcore*`, `httpx*`) to `INFO` so raw SSE payloads, HTTP wire chunks, confirmation tokens, bearer tokens, and `Authorization` headers cannot leak even when application-wide `DEBUG` logging is enabled, while preserving `INFO`/`WARNING`/`ERROR` diagnostics.
- **Tests:** Run `pytest tests/test_agent_mcp_client.py -v` against PostgreSQL 16.

## 15. Conversational Discovery Workflow (Phase 6.4)

Phase 6.4 implements the first working multi-turn conversational workflow (`POST /api/chat`, **non-streaming**) focused strictly on **restaurant discovery (`search_restaurants`)** and **menu discovery (`get_menu`)**:

- **Modules added:** `backend/app/agent/{intent,prompts,llm,discovery}.py`, `backend/app/schemas/chat.py`, `backend/app/api/chat.py`, plus `build_discovery_graph()` in `backend/app/agent/graph.py` (preserving Phase 6.2's `build_agent_graph()`).
- **Gemini integration:** Lazy `ChatGoogleGenerativeAI` with `.with_structured_output(ExtractedIntent)`, bounded timeout, `max_retries=1`, zero silent fallback to other providers, and deterministic fake extractor injection in tests.
- **Authoritative constraints:** Profile diet and allergens are loaded via `profile_service.get_profile()` (no new MCP tool) and **cannot** be weakened by user prompt text. Jain-friendly and allergen exclusions remain separate constraints.
- **ETA honesty:** Since `search_restaurants` does not return delivery ETA and `get_menu` returns `prep_minutes` only, ETA requests sort by `prep_minutes` ascending and note that exact delivery ETA is only computed at checkout preview.
- **Prompt-injection defense:** Catalog descriptions are stripped; untrusted catalog strings are wrapped in `<untrusted_data>` delimiters; injection-like dish/restaurant names are neutralized; grounded responses are formatted strictly from verified MCP outputs.
- **Tests:** Run `pytest tests/test_phase64_chat_workflow.py -v` against PostgreSQL 16.

## 16. Cart Management & Checkout Preview Preparation (Phase 6.5)

Phase 6.5 extends `POST /api/chat` and `build_discovery_graph()` to support conversational cart management (`add_to_cart`, `update_quantity` increases, `remove_item` limitation notice, `view_cart`) and `preview_order` checkout preview preparation via MCP — **without ever calling `place_order`**.

- **Modules:** Added [backend/app/agent/cart_ops.py](file:///C:/Users/abhin/Desktop/ACCIO/twiggy-genie/backend/app/agent/cart_ops.py); extended `intent.py` (`CartItemIntent`, `add_to_cart`, `update_quantity`, `remove_item`, `view_cart`, `checkout`), `prompts.py`, `graph.py`, `schemas/chat.py`, and `api/chat.py`.
- **MCP contract honesty:** The existing 8-tool MCP contract has no `remove_cart_item` or quantity-decrease tool; decreasing quantity or removing items honestly explains the limitation and directs callers to REST (`PUT/DELETE /api/cart/items/{id}`). Quantity increases compute exact delta after `view_cart` and pass `expected_version`.
- **Secret vault:** `preview_order` uses `AuthenticatedMCPClient.invoke_preview_order()`, persists Fernet-encrypted `confirmation_token` / `high_value_confirmation_token` solely in `agent_pending_previews` (matching preview `expires_at`), fails closed if `AGENT_SECRET_ENCRYPTION_KEY` is absent, and never exposes tokens to the LLM, `AgentState`, checkpoints, logs, or API responses.
- **Ambiguous write safety:** Write tools never auto-retry on transport failures; `add_to_cart` attempts a safe read-only `view_cart` refresh and tells the user the outcome could not be confirmed.
- **Phase 6.6 recommendation (vault pre-claim risk):** `claim_pending_preview_secret()` marks `consumed_at` before calling MCP `place_order`. If an MCP call fails with a deterministic rejection or transient error after claiming, the secret cannot be re-claimed. Phase 6.6 should introduce a short-lived lease/two-phase state (`claim_status`: `available` → `leased` → `consumed`, or `released_at` on deterministic non-placement errors while keeping ambiguous failures locked until reconciled via `track_order`/`list_orders`).
- **Tests:** Run `pytest tests/test_phase65_cart_preview.py -v` against PostgreSQL 16.

## 17. Explicit Confirmation & Lease-Safe Order Placement (Phase 6.6)

Phase 6.6 enables explicit, separate-turn confirmation, rejection, durable lease protection, read-only reconciliation, and order placement via MCP `place_order` while preserving all eight MCP tool contracts.

- **Migration `0004_preview_vault_lease`:** Adds `status` (`available`, `leased`, `reconciliation_required`, `consumed`, `cancelled`, `superseded`), `lease_token`, `leased_at`, `lease_expires_at`, `order_id`, `cancelled_at`, `superseded_at`, and `last_failure_code` to `agent_pending_previews` with strict CHECK constraints and partial unique index `uq_agent_pending_previews_active_preview` (`WHERE status IN ('available', 'leased', 'reconciliation_required')`). Zero changes to commerce tables.
- **Modules:** Added [backend/app/agent/confirmation.py](file:///C:/Users/abhin/Desktop/ACCIO/twiggy-genie/backend/app/agent/confirmation.py); extended `persistence.py` (atomic `available -> leased -> consumed` / `release` / `reconciliation_required` / `supersede` / `cancel` lifecycle), `mcp_client.py` (`invoke_place_order`), `order_repository.py` / `order_service.py` (read-only `get_order_by_preview` scoped strictly to `user_id`), `intent.py`, `prompts.py`, `state.py` (`awaiting_reconciliation`, `confirm_order`, `reject_confirmation`), `cart_ops.py`, `graph.py`, `schemas/chat.py`, and `api/chat.py`.
- **Consent & binding:** Never accepts LLM-generated consent booleans or preview IDs. Verifies raw incoming user utterance deterministically (`classify_confirmation_utterance`), requires a separate post-preview turn (`awaiting_order_confirm` / `awaiting_high_value_confirm`), and validates exact binding between `pending_confirmation`, `checkout_preview`, and the stored DB preview (`verify_preview_binding`).
- **Normal vs. high-value (`> ₹2,000.00`):** Exact `₹2,000.00` uses normal confirmation; totals strictly above `₹2,000.00` display an explicit high-value warning where one clear subsequent confirmation satisfies both requirements using the backend-generated HMAC token.
- **Ambiguous write & crash recovery:** Connects to MCP *before* leasing so handshake failures never reserve a preview. Never retries `place_order` on transport failures. Reconciles read-only via `orders(preview_id, user_id)` (no MCP `list_orders` tool invented); if still unknown, holds the row in `reconciliation_required`. Expired leases move to `reconciliation_required`, never back to `available`.
- **Tests:** Run `pytest tests/test_phase66_confirmation_orders.py -v` against PostgreSQL 16.

## 18. Security Audit & Reconciliation Operations Runbook (Phase 6.7)

- **Hardening applied:** Extended secret log redaction (`logging_security.py`) for unquoted key=value secrets, `x-api-key`/`x-goog-api-key`, and Fernet ciphertexts (`gAAAAAB...`); expanded prompt-injection heuristics and reused `sanitize_catalog_label()` across cart/preview/order formatters; rejected Unicode control/zero-width/BiDi characters in confirmation utterances; required `delivery_address` overrides in `_preview_order_node` to contain no injection pattern and appear verbatim in the authenticated user's raw message.
- **Reconciliation Runbook (`reconciliation_required` previews):**
  1. **Identify affected previews (read-only):**
     ```sql
     SELECT id, conversation_id, user_id, preview_id, status, total_amount,
            leased_at, lease_expires_at, expires_at, last_failure_code
     FROM agent_pending_previews
     WHERE status IN ('reconciliation_required', 'leased')
     ORDER BY created_at ASC;
     ```
  2. **Verify authoritative order & preview state (read-only):**
     ```sql
     SELECT o.id AS order_id, o.status AS order_status, o.created_at,
            p.consumed_at AS preview_consumed_at, p.expires_at AS preview_expires_at,
            c.status AS cart_status, c.version AS cart_version
     FROM order_previews p
     LEFT JOIN orders o ON o.preview_id = p.id AND o.user_id = p.user_id
     LEFT JOIN carts c ON c.id = p.cart_id AND c.user_id = p.user_id
     WHERE p.id = :preview_id AND p.user_id = :user_id;
     ```
  3. **If an `orders` row exists:** Reconcile forward only via `reconcile_preview_secret_with_order(session, vault_id=..., user_id=..., order_id=...)` (or let the user reply `"Confirm"` in the conversation, which runs read-only `order_service.get_order_by_preview()` and reconciles forward automatically).
  4. **If no `orders` row exists:** Keep the record blocked in `reconciliation_required` — **never** automatically release back to `available`. Verify no in-flight HTTP/DB worker remains active (check `pg_stat_activity`, application logs for `preview_id`, and ensure `order_previews.expires_at` has passed).
  5. **Retention / block duration:** Keep `reconciliation_required` rows blocked indefinitely for auditability until either an `orders` row is confirmed (resolved → `consumed`) or an operator explicitly confirms non-execution after `order_previews.expires_at` + grace window (e.g., 30 min) and records a ticketed cancellation (`status = 'cancelled'`, `cancelled_at = now()`, preserving `last_failure_code`).
  6. **Required evidence before manual intervention:** Server logs confirming no active transaction, `pg_stat_activity` check showing no open checkout transaction for the user/cart, `order_previews.consumed_at IS NULL`, `carts.status = 'active'`, and confirmation that `order_previews.expires_at` has elapsed.
- **Tests:** Run `pytest tests/test_phase67_security_audit.py -v` against PostgreSQL 16.