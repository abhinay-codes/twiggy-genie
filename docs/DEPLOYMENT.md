# Twiggy Genie — Deployment & Operations Guide

> **Deployment Status:** Infrastructure templates and CI configuration are prepared locally. **No public production deployment, live TLS certificate issuance, or live Gemini API verification has been performed yet.**

---

## 1. Environments Overview

| Mode | Compose File | Env Template | Notes |
| --- | --- | --- | --- |
| **Local dev** | `docker-compose.yml` | `backend/.env.example` | PostgreSQL only on `127.0.0.1:${POSTGRES_PORT}`; FastAPI runs via `uvicorn --reload`. |
| **Production** | `docker-compose.prod.yml` | `backend/.env.production.example` | Multi-stage non-root backend, internal-only PostgreSQL, optional Redis (`--profile distributed`), Caddy TLS/HSTS proxy on `80`/`443`. |

---

## 2. Container Build (`backend/Dockerfile`)

- Multi-stage build using `python:3.13.3-slim-bookworm`.
- `builder` stage installs pinned dependencies from `backend/requirements.txt` into `/opt/venv` and runs `pip check`.
- `runtime` stage copies only `/opt/venv`, `alembic.ini`, `alembic/`, `app/`, and `scripts/` (no compilers, tests, `.env`, `.git`, or raw datasets).
- Runs as non-root `appuser:appgroup` (UID/GID `10001`), with `CMD` executing `uvicorn` directly (exec form for clean `SIGTERM`, no `--reload`, `--no-server-header`).
- `HEALTHCHECK` probes `http://127.0.0.1:8000/health` using Python stdlib (`urllib.request`).

Build locally without secrets:

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie
docker build -t twiggy-genie-backend:local backend
```

Verify the runtime user is non-root:

```powershell
docker image inspect --format "{{.Config.User}}" twiggy-genie-backend:local
```

---

## 3. Local Development Compose

```powershell
cd C:\Users\abhin\Desktop\ACCIO\twiggy-genie
docker compose --env-file backend/.env up -d postgres
docker compose --env-file backend/.env ps
```

Named volume `twiggy-genie-postgres-data` preserves data across restarts. Never pass `-v` unless you intentionally want to destroy local data.

---

## 4. Production Compose (`docker-compose.prod.yml`)

1. Copy `backend/.env.production.example` to a secure location **outside git** (e.g., `/etc/twiggy/.env.prod`) and populate real secrets (`POSTGRES_PASSWORD`, `DATABASE_URL`, `DOMAIN`, `ACME_EMAIL`, `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS`, `AGENT_SECRET_ENCRYPTION_KEY`, `HIGH_VALUE_HMAC_SECRET`).
   - Do **not** commit `.env.prod`.
   - `HIGH_VALUE_HMAC_SECRET` must be at least 32 characters (required in `staging`/`production` for high-value checkout confirmation tokens). During secret rotation, set the outgoing key in `HIGH_VALUE_HMAC_PREVIOUS_SECRET` and the new key in `HIGH_VALUE_HMAC_SECRET` so in-flight previews verify cleanly until expired.
   - `GEMINI_API_KEY` is optional and **not** required for container startup or REST/MCP routes.
   - `ENABLE_EVAL_TOKEN_ENDPOINT`, `ENABLE_LEGACY_PROFILE_CREATE`, and `ENABLE_ORDER_SIMULATOR` remain strictly `false`.
2. Validate the rendered config:

```bash
docker compose -f docker-compose.prod.yml --env-file /etc/twiggy/.env.prod config
```

3. Run database migrations explicitly before shifting traffic:

```bash
docker compose -f docker-compose.prod.yml --env-file /etc/twiggy/.env.prod run --rm --no-deps backend alembic upgrade head
```

4. Start the stack (single-worker default):

```bash
docker compose -f docker-compose.prod.yml --env-file /etc/twiggy/.env.prod up -d --build
```

5. Start with shared Redis (`--profile distributed`) when running multiple workers/replicas (ensure optional `redis` Python client package is installed in your image and set `RATE_LIMIT_BACKEND=redis`, `RATE_LIMIT_REQUIRE_DISTRIBUTED=true`, `RATE_LIMIT_REDIS_URL=redis://:<REDIS_PASSWORD>@redis:6379/0`):

```bash
docker compose -f docker-compose.prod.yml --profile distributed --env-file /etc/twiggy/.env.prod up -d --build
```

---

## 5. Reverse Proxy & TLS/HSTS (`deploy/Caddyfile`)

- **Automatic TLS:** Provide real `DOMAIN` and `ACME_EMAIL` environment variables. Caddy redirects HTTP (`80`) → HTTPS (`443`) and issues/renews certificates.
- **Manual certificates:** Replace TLS settings in `deploy/Caddyfile` with `tls /etc/caddy/certs/fullchain.pem /etc/caddy/certs/privkey.pem` and mount certificates read-only.
- **HSTS:** Emitted **only** by Caddy after TLS termination (`max-age=31536000; includeSubDomains`). Never enable blindly on local HTTP.
- **MCP streaming:** `/mcp` disables proxy response buffering (`flush_interval -1`), forwards `Authorization`, `Mcp-Session-Id`, `MCP-Protocol-Version`, `Last-Event-ID`, and `X-Forwarded-*`, and applies `read_timeout 120s` / `write_timeout 120s`.
- **Internal port isolation:** Only ports `80` and `443` on `proxy` are published; `backend`, `postgres`, and `redis` live exclusively on `twiggy_internal` (`internal: true`).

---

## 6. MCP Scaling: Stateful vs. Stateless

| Mode | Setting | Scaling Requirement |
| --- | --- | --- |
| **Stateful (default in dev)** | `MCP_STATELESS_HTTP=false` | In-memory `Mcp-Session-Id` state per worker. Use `--workers 1` or sticky-session routing. |
| **Stateless (recommended in prod)** | `MCP_STATELESS_HTTP=true` | No process-local session affinity required; safe for multiple workers/replicas behind a load balancer. |

---

## 7. Distributed Rate Limiting (`RedisRateLimiter`)

- **Local dev / tests:** `RATE_LIMIT_BACKEND=memory` (zero Redis dependency; per-process sliding window).
- **Multi-replica prod:** Install the optional `redis` package, enable `--profile distributed`, and set:
  - `RATE_LIMIT_BACKEND=redis`
  - `RATE_LIMIT_REQUIRE_DISTRIBUTED=true`
  - `RATE_LIMIT_REDIS_URL=redis://:<REDIS_PASSWORD>@redis:6379/0` (never logged or exposed)
- **Fail-closed guarantee:** When `RATE_LIMIT_REQUIRE_DISTRIBUTED=true` or `RATE_LIMIT_BACKEND=redis`:
  - Startup rejects missing/invalid Redis URLs or `RATE_LIMIT_ENABLED=false`.
  - Runtime Redis outages return `503 RATE_LIMIT_UNAVAILABLE` — **never** silently falling back to per-process in-memory counting.
- **Atomic enforcement:** Uses a Redis Lua sliding-window script (`ZREMRANGEBYSCORE` / `ZCARD` / `ZADD` / `PEXPIRE`) with unique millisecond member IDs so concurrent replica requests never collide or race.
- **Note on optional `redis` package (deferred to deployment stage):** `backend/requirements.txt` intentionally does **not** pin `redis`; in-memory rate limiting remains the default. Install a reviewed, pinned `redis` wheel in your production image overlay when enabling `RATE_LIMIT_BACKEND=redis` and multi-replica deployments.

---

## 8. Observability, Health Checks, Migrations & Maintenance

### Observability & Correlation IDs
- **Structured logging:** Configured via `LOG_FORMAT` (`json` default in prod, or `text`) and `LOG_LEVEL` (`INFO` default). Secret/token/cookie/DSN/email/traceback redaction runs automatically via `logging_security.py`.
- **Correlation IDs (`X-Request-ID`):** Inbound `X-Request-ID` headers are strictly validated (safe ID generated when absent/invalid), echoed on all HTTP responses including sanitized `500` errors, exposed via CORS, and propagated to outbound MCP calls.
- **Prometheus metrics (`GET /metrics`):** Bounded-cardinality metrics registry exposed only when `metrics_endpoint_enabled` is true (defaults `false` / `404` in `staging`/`production` unless `METRICS_ENABLED=true`).

### Health Checks
- Liveness: `GET /health` → `200 {"status": "ok", ...}` (used by container `HEALTHCHECK`).
- Readiness: `GET /ready` → `200 {"status": "ready", ...}` or `503` checking PostgreSQL (and Redis when `RATE_LIMIT_BACKEND=redis`; used by Compose `backend` healthcheck).

### Migrations & Safe Test Migration Role Separation
- Current revision chain: `0001_initial_schema` → `0007_catalog_lower_indexes` (functional partial indexes `idx_restaurants_lower_city_active` and `idx_restaurants_lower_cuisine_active` where `is_active = true`; reversible via `downgrade()`).
- Check current revision: `alembic current`
- Upgrade forward: `alembic upgrade head`
- **Test DB role separation:** Pytest executes application sessions via `TEST_DATABASE_URL` and Alembic migrations via optional `TEST_MIGRATION_DATABASE_URL` (falling back to `TEST_DATABASE_URL` if unset). `conftest.py` enforces exact `(host, port, database)` equality and the `*_test` suffix without exposing credentials in errors.
- Roll back application code first to the previous image tag; only run `alembic downgrade <rev>` on **backward-compatible or verified backup-restored databases** (never blindly drop production columns containing live orders/vault secrets).

### Maintenance & Performance Smoke Scripts
- **Expired-data cleanup (`backend/scripts/purge_expired_data.py`):** Defaults to `--dry-run`; pass `--execute` to delete expired `auth_tokens`, terminal `agent_pending_previews`, unreferenced `order_previews`, and expired `agent_conversations` in bounded idempotent batches (`--batch-size`, `--retention-hours`). Refuses non-`_test` databases unless `--allow-non-test` is explicitly supplied. Never deletes `orders` or `reconciliation_required` rows.
- **Performance smoke benchmark (`backend/scripts/perf_smoke.py`):** Opt-in local benchmark measuring concurrent `GET /health` and `GET /api/restaurants?limit=10` latency (plus optional MCP `init+discover` timing via `--mcp-token-env <ENV_VAR_NAME>` and `--mcp-iters`). Makes zero Gemini calls, never reads `.env`, and never prints tokens.

### Backup & Restore Recommendations
- Schedule encrypted daily `pg_dump -Fc` backups of `prod_postgres_data` to off-host object storage with retention policies.
- Periodically test `pg_restore` into an **isolated non-production database**.
- Back up `AGENT_SECRET_ENCRYPTION_KEY` securely in a KMS/vault — losing it prevents decrypting existing pending-preview secrets (though existing orders remain intact).
