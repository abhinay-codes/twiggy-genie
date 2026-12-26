# Twiggy Genie – Planned API Modules

**Status:** Phase 1 – Initialization. No API endpoints are implemented yet. This document outlines the **planned** API module boundaries only; concrete routes, HTTP methods, and request/response schemas will be designed and documented in later phases.

## Planned Modules (`backend/app/api/`)

1. **System & Health Module (Planned)**
   - Service liveness and readiness checks once the FastAPI application is initialized.

2. **Authentication & Users Module (Planned)**
   - User registration, login/token issuance, and current-user profile management.

3. **Catalog Module (Planned)**
   - Restaurant listing, search/filtering, restaurant details, and menu browsing backed by ingested dataset records (preserving original dataset IDs).

4. **Cart Module (Planned)**
   - Creating, reading, updating, and clearing a user's active cart with backend validation of item availability and pricing.

5. **Orders Module (Planned)**
   - Order placement, validation, status tracking, and order history enforced through shared commerce services.

6. **Genie Agent / Conversation Module (Planned)**
   - Interface for the Next.js frontend to interact with the LangGraph-based Genie agent, keeping all commerce mutations routed through backend services and safety validations.

## Contract Principles

- Pydantic schemas (`backend/app/schemas/`) will define validated input and output contracts.
- Route handlers will remain thin and delegate business rules to `backend/app/services/`.
- Authentication, authorization, and safety validations will be enforced on the backend for every protected action.
