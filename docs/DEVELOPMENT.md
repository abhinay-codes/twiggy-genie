# Twiggy Genie – Development Guide & Conventions

**Status:** Phase 2.5 – Database Foundation implemented (SQLAlchemy 2.x models, Alembic initial migration, Docker PostgreSQL setup, idempotent dataset seed script, `/health` and `/ready` probes, and Pytest suite). Authentication APIs, commerce services, MCP tools, Genie agent, frontend, and evaluation framework are not implemented yet.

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
- Verify tests, migrations, and Git diffs before approving the next phase.
