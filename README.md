# Twiggy Genie

**Status:** Phase 4 – Backend REST APIs, commerce workflows, security hardening, order lifecycle simulation, and service-layer verification are complete. MCP server, LangGraph Genie agent, Next.js frontend, payment processing, and evaluation runner are not implemented yet.

## Overview

**Twiggy Genie** is an AI-powered food ordering platform that enables users to discover restaurants, browse menus, manage carts, and place orders through two planned AI interfaces:

1. **External AI assistants** connecting via the **Model Context Protocol (MCP)**.
2. **Twiggy Genie's own conversational AI agent**, built with LangGraph and Gemini.

Both interfaces will sit on top of the shared FastAPI commerce backend and PostgreSQL database implemented in Phases 2.5–3.7.

## Problem Being Solved

Traditional food ordering interfaces require manual browsing, filtering, and multi-step cart management. Meanwhile, connecting AI assistants directly to ordering workflows introduces consistency and safety risks if business logic is duplicated or bypassed. Twiggy Genie centralizes all commerce rules, dietary/allergen safety checks, pricing, and checkout validation inside backend services shared by human users and future AI clients.

## Implementation Status

### Implemented (Phases 2.5–3.7)
- **Database Foundation:** 13 PostgreSQL tables via SQLAlchemy 2.x models, Alembic initial migration, composite FKs, partial unique indexes, and CHECK constraints.
- **Dataset Seeding:** Idempotent upsert script loading `120` restaurants, `3,000` dishes, and `7` canonical allergens while preserving original IDs (`R001`–`R120`, `D0001`–`D3000`).
- **System Probes:** `GET /health` and `GET /ready`.
- **Restaurant, Menu & Dish APIs:** Filtering, safe substring search, allergen exclusions, deterministic sorting, pagination, and aggregated dish counts.
- **User Profiles:** Profile creation, retrieval, and updates supporting `veg`, `jain`, `eggetarian`, `nonveg`, and independent allergen exclusions.
- **Authentication:** `POST /api/eval/token` (24h opaque bearer tokens, SHA-256 hashed at rest), `POST /api/auth/revoke` (row-locked), and strict ownership checks on protected routes.
- **Shopping Cart:** Active cart management with single-restaurant integrity, live `Decimal` pricing (Option A), `carts.version` optimistic concurrency, `SELECT ... FOR UPDATE`, and empty-cart invariant.
- **Checkout & Orders:** 10-minute expiring previews, canonical SHA-256 `cart_hash` price-drift protection, preview-bound HMAC high-value confirmation (`total_amount > 2000.00`), non-blocking budget warnings, atomic single-use order placement with immutable snapshots, order lifecycle state machine (`confirmed → preparing → out_for_delivery → delivered` + `confirmed → cancelled`) with nullable lifecycle timestamps (Migration `0002`), guarded eval-only deterministic simulator (`ENABLE_ORDER_SIMULATOR=false` default), tracking timelines, and idempotent cancellation.

### Planned (Not Yet Implemented)
- **MCP Server:** Exposing shared commerce services via the official Python MCP SDK.
- **Genie Conversational Agent:** Multi-step LangGraph + Gemini agent calling the same backend services.
- **Web Frontend:** Next.js + TypeScript interface under `apps/web/`.
- **Password Auth & Payments:** Registered user login/registration and payment/refund processing.
- **Evaluation Framework:** Automated scenarios, runners, and reports under `evals/`.

## Technology Stack

| Layer | Technology | Status |
| --- | --- | --- |
| Backend | Python 3.13 + FastAPI + Uvicorn | Implemented |
| Database | PostgreSQL (Docker Compose `postgres:16-alpine`; tested on PG 18.6) | Implemented |
| ORM | SQLAlchemy 2.x | Implemented |
| Migrations | Alembic | Implemented |
| Validation & Settings | Pydantic v2 / `pydantic-settings` | Implemented |
| Password Hashing | `pwdlib[argon2]` | Installed (login planned) |
| Testing | Pytest + httpx | Implemented |
| MCP Integration | Official Python MCP SDK | Planned |
| AI Orchestration | LangGraph | Planned |
| LLM | Gemini API (`google-genai`) | Planned |
| Frontend | Next.js + TypeScript | Planned |

## Repository Structure

- `apps/web/` – Planned Next.js frontend.
- `backend/app/api/` – FastAPI routers (`restaurants`, `dishes`, `profiles`, `auth`, `cart`, `orders`).
- `backend/app/core/` – Configuration, database engine/sessions, and cryptographic token helpers.
- `backend/app/models/` – 13 SQLAlchemy 2.x ORM models.
- `backend/app/schemas/` – Pydantic v2 request/response contracts.
- `backend/app/repositories/` – SQLAlchemy 2.x data-access repositories.
- `backend/app/services/` – HTTP-agnostic shared commerce services.
- `backend/app/mcp/` – Planned MCP server.
- `backend/app/agent/` – Planned LangGraph Genie agent.
- `backend/alembic/` – Database migrations.
- `backend/scripts/` – Idempotent catalog seed script (`seed_dataset.py`).
- `backend/tests/` – Unit, constraint, API, integration, and real-PostgreSQL concurrency tests.
- `dataset/raw/` – Raw source dataset (gitignored / untracked; original IDs preserved).
- `evals/` – Planned evaluation scenarios, scripts, and results.
- `docs/` – [ARCHITECTURE.md](docs/ARCHITECTURE.md), [API.md](docs/API.md), [DEVELOPMENT.md](docs/DEVELOPMENT.md), [DATASET_ANALYSIS.md](docs/DATASET_ANALYSIS.md), [DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md), [ER_DIAGRAM.md](docs/ER_DIAGRAM.md), [PHYSICAL_SCHEMA_DESIGN.md](docs/PHYSICAL_SCHEMA_DESIGN.md).

## Local Setup

See the complete Windows PowerShell setup, Docker Compose PostgreSQL, Alembic migration, seeding, Pytest, and FastAPI runbook in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
