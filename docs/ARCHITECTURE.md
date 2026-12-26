# Twiggy Genie – Planned Architecture

**Status:** Phase 1 – Initialization. This document describes the **planned** architecture only; none of the components below are implemented yet.

## Architectural Overview

Twiggy Genie separates user-facing interfaces, AI orchestration, MCP integration, and core commerce logic so that ordering rules remain consistent and testable regardless of how a user interacts with the platform.

```mermaid
flowchart TD
    Web["Next.js Frontend (apps/web)"] --> API["FastAPI Commerce Backend (backend/app/api)"]
    ExtAI["External AI Assistants"] --> MCP["MCP Server (backend/app/mcp)"]
    API --> Agent["LangGraph Genie Agent (backend/app/agent)"]
    API --> Services["Shared Commerce Services (backend/app/services)"]
    MCP --> Services
    Agent --> Services
    Services --> Repos["Repositories (backend/app/repositories)"]
    Repos --> DB["PostgreSQL Database (SQLAlchemy + Alembic)"]
    Evals["Evaluation Framework (evals/)"] -.-> Agent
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
  - `core/`: Application configuration, environment settings (`pydantic-settings`), security, and cross-cutting utilities.
  - `models/`: SQLAlchemy ORM models.
  - `schemas/`: Pydantic request/response and internal validation schemas.
  - `services/`: Authoritative commerce business logic and safety validations.
  - `repositories/`: Data-access layer abstracting SQLAlchemy queries from business rules.

### 3. PostgreSQL Database
- Primary relational store managed via SQLAlchemy and Alembic migrations.
- Stores users, restaurants, menu items, carts, orders, and related entities.
- Planned dataset ingestion (`dataset/raw/`) will preserve the original dataset IDs rather than discarding or arbitrarily renumbering them.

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
- `evals/scenarios/`: Planned test cases covering ordering flows, edge cases, and safety checks.
- `evals/scripts/`: Planned runners to evaluate Genie agent and MCP tool behavior.
- `evals/results/`: Output directory for evaluation runs.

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
