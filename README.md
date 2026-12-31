# Twiggy Genie

**Status:** Core backend, authenticated MCP server, LangGraph Genie agent, Next.js web app (`apps/web/`), observability, and production deployment templates are implemented and committed (`bc3cbce`). Latest full backend regression (F8.4): **265 passed, 0 skipped, 0 failed**; frontend checks (F8.6): **39/39 passed**, lint/typecheck/standalone build clean. Live cloud deployment (TLS/ACME, Docker image build verification on host, off-host encrypted backups & restore drill), Redis multi-replica wiring, live Gemini evaluation suite (`evals/scenarios/live_gemini_suite.json`), and payment/real-world delivery integrations remain pending.

## Overview

**Twiggy Genie** is an AI-powered food ordering platform that enables users to discover restaurants, browse menus, manage carts, and place orders through two AI interfaces sharing one authoritative FastAPI commerce backend and PostgreSQL database:

1. **External AI assistants** connecting via the **Model Context Protocol (MCP)** at `/mcp` (Streamable HTTP, `mcp==2.4.1`).
2. **Twiggy Genie's own conversational AI agent**, built with **LangGraph** and **Google Gemini** (`POST /api/chat`).

## Problem Being Solved

Traditional food ordering interfaces require manual browsing, filtering, and multi-step cart management. Meanwhile, connecting AI assistants directly to ordering workflows introduces consistency and safety risks if business logic is duplicated or bypassed. Twiggy Genie centralizes all commerce rules, dietary/allergen safety checks, pricing, high-value confirmation (`> ₹2,000.00`), and checkout validation inside backend services shared by REST, MCP, and LangGraph.

## Implementation Status

### Implemented (Backend & Frontend — Live Cloud / External Infra Still Pending)
- **Database Foundation (Migrations `0001`–`0007`):** 13 commerce tables + 2 agent tables (`agent_conversations`, `agent_pending_previews`) via SQLAlchemy 2.x and Alembic migrations `0001_initial_schema` → `0007_catalog_lower_indexes` (functional partial indexes on active restaurants for `lower(city)` and `lower(cuisine)`).
- **Web Frontend (`apps/web/`):** Next.js 15 App Router (TypeScript strict, Tailwind CSS v4, Zod) with `12` pages and `20` BFF Route Handlers (`Browser → Next.js BFF → FastAPI → LangGraph → MCP`), AES-256-GCM encrypted `HttpOnly` session cookie (`tg_session`), fail-closed CSRF (`APP_ORIGIN`), CSP/security headers, standalone output, multi-stage non-root `apps/web/Dockerfile`, and `39` Vitest tests.
- **Dataset Seeding:** Idempotent upsert script loading `120` restaurants (`R001`–`R120`), `3,000` dishes (`D0001`–`D3000`), and `7` canonical allergens.
- **System Probes & Observability:** `GET /health` (liveness), `GET /ready` (DB + optional Redis readiness; records `twiggy_readiness_failures_total`), `GET /metrics` (bounded-cardinality Prometheus metrics, controlled by `METRICS_ENABLED`; disabled with `404` by default in `staging`/`production`), `X-Request-ID` correlation header (validated, echoed, CORS-exposed, propagated to `/mcp`), and configurable structured logging (`LOG_FORMAT=json|text`, `LOG_LEVEL`) with secret/PII/traceback redaction.
- **Commerce REST APIs & Customer Auth (Phases 3–4, 8.4):** Restaurants, menus/dishes, profiles (`veg`, `jain`, `eggetarian`, `nonveg` + independent allergens), Argon2id registration/login/password-change/logout-all plus env-gated opaque bearer-token auth (`POST /api/eval/token`, `POST /api/auth/revoke`), cart (live `Decimal` pricing, single-restaurant rule, `carts.version`), expiring checkout previews (`cart_hash`, `PRICE_DRIFT`), atomic single-use order placement, high-value HMAC confirmation (`> ₹2,000.00`, configured via `HIGH_VALUE_HMAC_SECRET` and optional `HIGH_VALUE_HMAC_PREVIOUS_SECRET` rotation), order lifecycle state machine, guarded eval-only simulator (`ENABLE_ORDER_SIMULATOR=false` default), tracking timelines, and idempotent cancellation.
- **Remote MCP Server (Phase 5):** Authenticated Streamable HTTP endpoint at `/mcp` exposing all 8 tools (`search_restaurants`, `get_menu`, `view_cart`, `track_order`, `add_to_cart`, `preview_order`, `place_order`, `cancel_order`) with cross-user session isolation and DNS-rebinding protection.
- **LangGraph Genie Agent (Phases 6, 8.5):**
  - `POST /api/chat` (non-streaming) with PostgreSQL checkpoint persistence (`langgraph_checkpoints` schema, `CHECKPOINTER_AUTO_SETUP=false` in `staging`/`production`), per-conversation DB turn lease (`409 CONVERSATION_BUSY`), and per-turn timeout (`AGENT_TURN_TIMEOUT_SECONDS`, `504 CHAT_TIMEOUT`).
  - `AuthenticatedMCPClient` (`httpx2`, exact 8-tool allowlist, read 1-retry / write 0-retry, secret stripping).
  - Multi-turn discovery, menu filtering, positional/follow-up context, read-only dish info (`dish_info` node), cart management, checkout preview, **explicit separate-turn confirmation** for order placement and cancellation, order tracking, rejection, high-value warning (`> ₹2,000.00`), and Fernet-encrypted `agent_pending_previews` vault with composite ownership FKs and 6-state lease & reconciliation lifecycle (`available`, `leased`, `reconciliation_required`, `consumed`, `cancelled`, `superseded`).
  - Prompt-injection red-team hardening (`<untrusted_data>` framing, catalog description stripping, label sanitization, raw-message delivery-address override guard, Unicode zero-width/BiDi spoofing rejection) and `DEBUG`-level secret log redaction.
- **Maintenance, Provisioning & Backup Templates:** `backend/scripts/setup_checkpointer.py` (least-privilege pre-provisioning & `--verify-only`), `backend/scripts/purge_expired_data.py` (dry-run default, `--execute`, `--batch-size`, `--retention-hours`, `--prune-orphaned-checkpoints`, `--allow-non-test`), `backend/scripts/perf_smoke.py` (opt-in local HTTP/MCP init timing; zero Gemini calls), and `deploy/scripts/backup_postgres.sh` / `verify_restore_postgres.sh` (operational templates requiring external storage/scheduling).

### Planned / Deferred / External Prerequisites
- **Live Cloud Deployment & Verification:** Real domain, TLS/ACME, host Docker image builds, `caddy validate`, `sh -n`, live >30s `/api/chat` staging test, automated off-host encrypted backups + `*_restore_test` drill, and external monitoring/alerting.
- **Live Gemini Evaluation:** Opt-in harness exists under `evals/` (`CORE-30` and `Original-40` deterministic baselines recorded); live run of `live_gemini_suite.json` remains deferred.
- **Distributed Redis Deployment:** Optional `RATE_LIMIT_BACKEND=redis` integration is implemented in code, but the `redis` Python client package is not pinned in `backend/requirements.txt` and is deferred to the distributed deployment stage (in-memory rate limiting remains default).
- **Payments, Email Verification & Streaming Chat:** Payment/refund processing, email verification on registration, real-world restaurant/delivery webhooks, and streaming SSE responses.

## Technology Stack

| Layer | Technology | Status |
| --- | --- | --- |
| Backend | Python 3.13 + FastAPI + Uvicorn | Implemented |
| Database | PostgreSQL 16 (`postgres:16-alpine`) | Implemented |
| ORM & Migrations | SQLAlchemy 2.x + Alembic (`0001`–`0007`) | Implemented |
| Validation & Settings | Pydantic v2 / `pydantic-settings` | Implemented |
| MCP Server & Client | Official Python MCP SDK (`mcp==2.4.1`) | Implemented |
| AI Orchestration | LangGraph (`1.3.6`) + PostgreSQL checkpointer | Implemented |
| LLM | Google Gemini (`langchain-google-genai`, `google-genai`) | Implemented |
| Testing | Pytest + `httpx` / `httpx2` + Vitest / RTL | Implemented |
| Frontend | Next.js 15 App Router + TypeScript + Tailwind CSS v4 | Implemented (`apps/web/`) |

## Local Setup & Quickstart (Windows PowerShell)

### 1. Database & Environment Setup
1. Copy `backend/.env.example` to `backend/.env` and fill in local values (never commit `backend/.env`).
2. Key environment variables:
   - `DATABASE_URL` / `TEST_DATABASE_URL` (test DB name must end with `_test`)
   - `TEST_MIGRATION_DATABASE_URL` (optional owner-role migration URL for pytest; must match `TEST_DATABASE_URL` host, port, and `*_test` database name)
   - `HIGH_VALUE_HMAC_SECRET` / `HIGH_VALUE_HMAC_PREVIOUS_SECRET` (min 32 chars each; required for high-value confirmation signing/rotation in `staging`/`production`)
   - `LOG_FORMAT` (`json` or `text`), `LOG_LEVEL`, `METRICS_ENABLED` (optional override for `GET /metrics`)
   - `GEMINI_API_KEY` (required only for live `POST /api/chat` Gemini calls)
   - `AGENT_SECRET_ENCRYPTION_KEY` (dedicated Fernet key; generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
   - `MCP_SERVER_URL` (default `http://127.0.0.1:8000/mcp`)
   - `AGENT_CHECKPOINT_SCHEMA` (default `langgraph_checkpoints`)
   - `ENABLE_ORDER_SIMULATOR` (default `false`)
3. Start PostgreSQL (`docker compose --env-file backend/.env up -d postgres`), then migrate and seed:
   ```powershell
   cd backend
   .\.venv\Scripts\Activate.ps1
   alembic upgrade head
   python scripts\seed_dataset.py
   uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

### 2. Obtain an Evaluation Token
`POST /api/eval/token` accepts profile constraints and returns both `token` and `access_token` (identical bearer token, valid 24h, stored SHA-256 hashed at rest):
```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/eval/token `
  -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":[],"city":"Bengaluru","budget":500}'
```

### 3. Connect an MCP Client
Point any Streamable HTTP MCP client at `http://127.0.0.1:8000/mcp` with header `Authorization: Bearer <token>`. All 8 commerce tools (`search_restaurants`, `get_menu`, `view_cart`, `track_order`, `add_to_cart`, `preview_order`, `place_order`, `cancel_order`) share the exact backend services and enforce caller ownership from the bearer token.

### 4. Use Genie (`POST /api/chat`)
Send authenticated requests to `POST http://127.0.0.1:8000/api/chat` with `{"message": "Find vegetarian food in Bengaluru", "conversation_id": "<optional UUID>"}`. Genie discovers restaurants/menus, manages your cart, shows a checkout preview with exact items and totals, and requires an **explicit separate-turn confirmation** (`"Confirm"` / `"Yes, place the order"`) before calling `place_order`. Orders strictly above `₹2,000.00` include an additional high-value warning.

### 5. Run Tests & Maintenance Scripts
```powershell
cd backend
# Set TEST_DATABASE_URL (and optionally owner-role TEST_MIGRATION_DATABASE_URL) in your session
.\.venv\Scripts\python.exe -m pytest -m "not db" -v
.\.venv\Scripts\python.exe -m pytest -v

# Expired-data maintenance (dry-run by default; pass --execute to delete in bounded batches)
.\.venv\Scripts\python.exe scripts\purge_expired_data.py --retention-hours 24 --batch-size 100

# Opt-in local performance smoke benchmark (zero Gemini calls)
.\.venv\Scripts\python.exe scripts\perf_smoke.py --base-url http://127.0.0.1:8000 --requests 20 --concurrency 5
```

## Future Enhancements & Requirements — Real-World Order Tracking

Genuine, real-world order-status tracking requires external operational systems beyond the current backend order state machine. The following requirements describe future integrations rather than implemented functionality:

### A. Restaurant Order Management Integration
- Restaurants will need an order-management system, POS integration, or dedicated order queue/display screen.
- The restaurant should receive incoming orders and manage kitchen preparation.
- Restaurant staff or the connected system should update statuses such as **Preparing** and **Ready for Pickup**.
- Status updates should reach Twiggy Genie through authenticated APIs or webhooks.

### B. Delivery Partner Integration
- A separate delivery-agent application or integration with an existing delivery platform will be required.
- When a delivery agent collects an order, the delivery application should send a verified pickup event.
- Twiggy Genie should then update the order to **Out for Delivery**.
- Once the delivery agent confirms successful delivery, the system should update the order to **Delivered**.

### C. Backend and Event Architecture
- Authenticated event communication between restaurant/delivery systems and Twiggy Genie.
- Event payload validation and duplicate-event prevention (idempotency).
- Strict order-status transition validation enforced by the backend state machine.
- Persistent status history and audit trail.
- Customer notifications when meaningful status changes occur.
- Integration failure handling and retry mechanisms.

### D. Optional Demonstration Mode
- A configurable, time-based status simulation could be introduced for demonstrations or testing.
- Simulated status changes must be clearly distinguished from actual restaurant and delivery-agent confirmations.
- Simulated events must never be represented as genuine delivery activity.

### E. Current Scope and Limitations
The current project does **not** implement:
- Restaurant POS or order queue/display integration.
- A restaurant staff application.
- A delivery-agent application.
- Live delivery-partner integration.
- Verified real-world preparation, pickup, or delivery events.

These are future integration requirements that may require additional applications, infrastructure, APIs, and operational partnerships. Payment and refund processing also remain unimplemented.

## Security, Confirmation & Known Limitations
- **Confirmation safety:** Preview requests never place orders; model-generated booleans (`user_confirmed=true`) are rejected; confirmation requires an explicit affirmative reply in a separate turn verified deterministically against the raw message.
- **Ambiguous writes & vault:** `place_order` is never retried automatically on transport failures. The `agent_pending_previews` vault uses atomic leases (`available → leased → consumed`) and holds uncertain outcomes in `reconciliation_required` (see runbook in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)).
- **Known limitations:**
  - `POST /api/profiles` and `POST /api/eval/token` are disabled by default (`403`) in `staging`/`production` unless explicitly enabled for legacy/evaluation provisioning.
  - Cart item removal, cart clear, and quantity decreases are not in the 8-tool MCP contract (use REST `PUT`/`DELETE /api/cart/items/{id}`, or Genie Chat's `update_quantity`/`remove_item` nodes).
  - `POST /api/chat` is non-streaming (supports restaurant/menu discovery, dish info, cart updates, checkout preview, order confirmation/rejection, tracking, and explicit-confirmation cancellation).
  - Registration does not yet include email verification; BFF→backend calls currently share the `web` container's internal IP for backend per-IP rate limiting.

See full guides in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/API.md](docs/API.md), and [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
