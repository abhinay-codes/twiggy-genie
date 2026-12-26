# Twiggy Genie

**Status:** Phase 1 – Initialization (repository structure and documentation only; no application code, APIs, database models, MCP tools, or AI agents are implemented yet).

## Overview

**Twiggy Genie** is an AI-powered food ordering platform that enables users to discover restaurants, browse menus, manage carts, and place orders through two AI interfaces:

1. **External AI assistants** connecting via the **Model Context Protocol (MCP)**.
2. **Twiggy Genie's own conversational AI agent**, built with LangGraph and Gemini.

Both interfaces are planned to operate on top of a single, shared FastAPI commerce backend and PostgreSQL database.

## Problem Being Solved

Traditional food ordering interfaces require manual browsing, filtering, and multi-step cart management. Meanwhile, connecting AI assistants directly to ordering workflows introduces consistency and safety risks if business logic is duplicated or bypassed. Twiggy Genie aims to unify conversational discovery and ordering with strict, centralized backend validation so that both human users and AI clients rely on the same commerce rules.

## Planned Main Features

All features below are **planned** and not yet implemented:

- **Commerce Core:** Restaurant and menu browsing, search/filtering, cart management, and order lifecycle handling.
- **Data Ingestion:** Importing food/restaurant dataset records while preserving original dataset IDs.
- **Authentication & Safety:** User authentication, authorization, and backend-enforced ordering and validation rules.
- **MCP Server:** Exposing commerce capabilities to external AI assistants using the official Python MCP SDK.
- **Genie Conversational Agent:** Multi-step conversational ordering powered by LangGraph and Gemini, calling the same backend services.
- **Web Frontend:** Next.js + TypeScript interface for users to browse and interact with Twiggy Genie.
- **Evaluation Framework:** Structured scenarios, scripts, and result artifacts to evaluate agent and MCP tool behavior.

## Technology Stack

| Layer | Planned Technology |
| --- | --- |
| Frontend | Next.js + TypeScript |
| Backend | Python + FastAPI |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Migrations | Alembic |
| MCP Integration | Official Python MCP SDK |
| AI Orchestration | LangGraph |
| LLM | Gemini API (`google-genai`) |
| Validation & Settings | Pydantic / `pydantic-settings` |
| Testing | Pytest |
| Version Control | Git |
| Containerization | Docker |

## High-Level Architecture

The repository separates the platform into clear, loosely coupled modules:

- `apps/web/` – Planned Next.js frontend.
- `backend/app/api/` – Planned FastAPI route modules.
- `backend/app/core/` – Planned configuration, security, and shared utilities.
- `backend/app/models/` – Planned SQLAlchemy database models.
- `backend/app/schemas/` – Planned Pydantic schemas.
- `backend/app/repositories/` – Planned data-access layer.
- `backend/app/services/` – Planned shared commerce business logic.
- `backend/app/mcp/` – Planned MCP server wrapping shared commerce services.
- `backend/app/agent/` – Planned LangGraph-based Genie agent calling shared commerce services.
- `backend/tests/` – Planned backend test suite.
- `dataset/raw/` – Raw source dataset storage (original IDs to be preserved during ingestion).
- `evals/` – Planned evaluation scenarios, scripts, and results.
- `docs/` – Architecture, API, and development documentation.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/API.md](docs/API.md), and [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for details.

## Development Phases

- **Phase 1 – Initialization (Current):** Repository structure, initial dependency list, environment template, `.gitignore`, Git initialization, and baseline documentation.
- **Future Phases (Planned):** Backend core setup, database schema and migrations, dataset ingestion, commerce services and APIs, authentication and safety validations, MCP server, LangGraph Genie agent, Next.js frontend, Docker orchestration, and evaluation suite. *(Exact phase breakdown to be confirmed after Phase 1 review.)*

## Local Setup (Planned)

Application setup and runtime instructions are **not yet applicable** in Phase 1 because no packages are installed and no runnable services exist yet.

Planned setup steps for future phases:

1. **Prerequisites (planned):** Python, Node.js, PostgreSQL, Docker, and a Gemini API key.
2. **Environment configuration (planned):** Copy `backend/.env.example` to `backend/.env` and populate local values (never commit `.env`).
3. **Backend dependencies (planned):** Create a Python virtual environment and install packages from `backend/requirements.txt`.
4. **Database & migrations (planned):** Start PostgreSQL (locally or via `docker-compose.yml`) and apply Alembic migrations.
5. **Running backend, MCP server, agent, and frontend (planned):** To be documented as each phase is implemented.
6. **Running tests and evaluations (planned):** Run Pytest under `backend/` and evaluation scripts under `evals/`.
