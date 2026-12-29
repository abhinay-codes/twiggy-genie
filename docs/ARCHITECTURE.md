# Twiggy Genie – Architecture

**Status:** Backend implemented through Phase 8.7 (FastAPI commerce backend, authenticated remote MCP server `/mcp`, LangGraph Genie agent `POST /api/chat`, observability/metrics/`X-Request-ID`, and deterministic evaluation artifacts under `evals/`). Live PostgreSQL verification of migration `0007_catalog_lower_indexes`, live Gemini API evaluation, optional Redis deployment wiring, and the Next.js frontend (`apps/web/`) remain pending.

## Architectural Overview

Twiggy Genie separates user-facing interfaces, AI orchestration, MCP integration, and core commerce logic so that ordering rules remain consistent and testable regardless of how a user interacts with the platform.

```mermaid
flowchart TD
    Web["Next.js Frontend (apps/web, planned)"] --> API["FastAPI Backend (backend/app/api)"]
    ExtAI["External AI Assistants"] --> MCP["MCP Server (/mcp, backend/app/mcp)"]
    API --> Agent["LangGraph Genie Agent (backend/app/agent)"]
    Agent -->|"AuthenticatedMCPClient (Streamable HTTP)"| MCP
    API --> Services["Shared Commerce Services (backend/app/services)"]
    MCP --> Services
    Services --> Repos["Repositories (backend/app/repositories)"]
    Repos --> DB["PostgreSQL 16 (SQLAlchemy + Alembic 0001-0007)"]
    API -.->|"Optional RATE_LIMIT_BACKEND=redis"| Redis["Redis (deferred deployment component)"]
    API --> Obs["Observability: X-Request-ID, JSON logs, /metrics"]
    Agent --> Vault["Preview Secret Vault & Checkpoints (PG16)"]
    Evals["Evaluation Framework (evals/, deterministic done; live deferred)"] -.-> Agent
    Evals -.-> MCP
```

## Planned Components

### 1. Next.js Frontend (`apps/web/`)
- TypeScript web application providing the human-facing UI for restaurant discovery, menu browsing, cart management, order history, and conversing with the Genie agent.
- Communicates with the FastAPI backend through defined HTTP APIs; it will not contain authoritative commerce rules or direct database access.

### 2. FastAPI Commerce Backend (`backend/app/`)
- Hosts the authoritative commerce domain logic and HTTP API layer.
- Organized into modular layers:
  - `api/`: HTTP transport layer (request parsing, auth dependencies, response serialization).
  - `core/`: Application configuration (`pydantic-settings`), security, structured logging and secret redaction (`logging_security.py`), correlation IDs and Prometheus metrics (`observability.py`), edge/rate-limit middleware (`middleware.py`), constants, exceptions, and shared utilities.
  - `scripts/`: `seed_dataset.py`, `purge_expired_data.py` (expired non-financial data cleanup, dry-run default), and `perf_smoke.py` (opt-in local HTTP/MCP init timing).
  - `models/`: SQLAlchemy ORM models.
  - `schemas/`: Pydantic request/response and internal validation schemas.
  - `services/`: Authoritative commerce business logic and safety validations.
  - `repositories/`: Data-access layer abstracting SQLAlchemy queries from business rules.

### 3. PostgreSQL Database
- Primary relational store managed via SQLAlchemy 2.x and Alembic migrations `0001_initial_schema` through `0007_catalog_lower_indexes` (case-insensitive partial indexes on active restaurants for `lower(city)` and `lower(cuisine)`).
- Stores users, profiles, restaurants, menu items, carts, order previews, orders, auth tokens, and agent persistence tables (`agent_conversations`, `agent_pending_previews`).
- Dataset ingestion (`scripts/seed_dataset.py`) preserves the original dataset IDs.
- High-value checkout confirmation (`> ₹2,000.00`) uses HMAC-SHA256 signing via `HIGH_VALUE_HMAC_SECRET` (with optional `HIGH_VALUE_HMAC_PREVIOUS_SECRET` rotation).

### 4. MCP Server (`backend/app/mcp/`)
- Built with the official Python MCP SDK.
- Exposes Twiggy Genie's discovery and ordering capabilities to external AI assistants.
- Acts strictly as a protocol adapter: MCP tools must call the shared commerce services in `backend/app/services/` instead of duplicating business logic or accessing the database directly.

### 5. LangGraph-Based Genie Agent (`backend/app/agent/`)
- Built with LangGraph and the Gemini API (`google-genai`).
- Provides the platform's own conversational ordering experience.
- Orchestrates intent understanding, tool selection, and multi-turn conversation state.
- Calls the exact same shared commerce services as the REST API and MCP server.

### 6. Evaluation Framework (`evals/`)
- `evals/scenarios/`: Deterministic core, original 40 adapted intents, and opt-in live Gemini scenario suites.
- `evals/scripts/`: Deterministic evaluation harness and opt-in live Gemini runner (`live_runner.py`, not yet executed against live Gemini API).
- `evals/results/`: Saved deterministic baseline reports and artifacts from Phases 7.2–7.4.

### 7. Optional Distributed Rate Limiting (Deferred)
- In-memory sliding-window rate limiting (`RATE_LIMIT_BACKEND=memory`) is the active default.
- Optional Redis Lua rate limiting (`RATE_LIMIT_BACKEND=redis`) is implemented for multi-replica deployments, while the `redis` Python client package is intentionally deferred to the distributed deployment stage.

## Shared Service Boundary

A core design principle of Twiggy Genie is that **the Genie agent, the MCP server, and the FastAPI REST API all share the same commerce business services**:

- Business rules (pricing, availability, cart constraints, order state transitions, safety checks) live once in `backend/app/services/`.
- No duplicate ordering logic may be placed inside MCP tool handlers, LangGraph nodes, or frontend components.
- Agent-generated decisions and MCP tool calls must **never bypass backend safety validations**.

## Guiding Architectural Rules

1. Maintain strict separation between frontend, backend, MCP, and agent modules.
2. Keep commerce business logic in `backend/app/services/`.
3. MCP tools must call shared commerce services rather than duplicating business logic.
4. Agent-generated decisions must never bypass backend safety validations.
5. Never commit API keys, passwords, or other secrets.
6. Preserve the dataset's original IDs when ingestion is implemented.
7. Keep modules small, explicit, and easy to test.
