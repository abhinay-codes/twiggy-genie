# Twiggy Genie – Development Conventions

**Status:** Phase 1 – Initialization. These conventions guide how the repository will be developed across upcoming phases.

## 1. Git Workflow

- The default branch is `main`.
- Keep `main` clean and reviewable; develop each phase or feature on a focused branch (e.g., `feat/...`, `fix/...`, `docs/...`, `chore/...`).
- Review all changes (`git status` and `git diff`) before committing.
- Do not commit directly to remote repositories or push without explicit approval.
- Keep commits small, focused, and scoped to a single logical change.

## 2. Commit Message Conventions

Use clear, imperative commit messages following the Conventional Commits format:

`<type>(<scope>): <short summary>`

Common types:

- `feat`: New functionality
- `fix`: Bug fix
- `docs`: Documentation updates
- `chore`: Repository setup, tooling, or maintenance
- `refactor`: Code restructuring without behavior changes
- `test`: Adding or updating tests

Examples:

- `chore(repo): initialize project structure for phase 1`
- `docs(architecture): outline shared commerce service boundary`

## 3. Testing Expectations

- Backend tests will live in `backend/tests/` and run with **Pytest**.
- Keep business logic inside `backend/app/services/` so it can be unit tested independently of FastAPI, MCP, and LangGraph.
- Add integration tests for repositories, API routes, and MCP tool adapters as those phases are built.
- Add safety validation tests verifying that invalid or agent-generated actions are rejected by backend services.
- Evaluation scenarios, runners, and output artifacts for agent and MCP quality belong under `evals/`.

## 4. Environment Variable Management

- Store variable templates in `backend/.env.example` (tracked by Git) with placeholder values only.
- Store real local values in `backend/.env` (excluded by `.gitignore`).
- Never hardcode or commit API keys, database passwords, JWT secrets, or other credentials.
- In later phases, load and validate configuration centrally via `pydantic-settings` inside `backend/app/core/`.

## 5. Phase-by-Phase Development

- Build Twiggy Genie incrementally in distinct, reviewable phases.
- Complete only the scope of the active phase; avoid premature boilerplate or speculative implementations.
- Update relevant documentation (`README.md`, `docs/ARCHITECTURE.md`, `docs/API.md`, `docs/DEVELOPMENT.md`) as modules are actually implemented.
- Verify structure, tests, and diffs before approving each phase and moving to the next.
