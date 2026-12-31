"""Phase 8.3 automated validation tests for Dockerfile, Compose, CI, deps, Redis RL & docs."""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging_security import redact_sensitive_log_text
from app.core.middleware import (
    InMemoryRateLimiter,
    RateLimitBackendError,
    RateLimitMiddleware,
    RedisRateLimiter,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent


def _make_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit",
    )
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


# ---------------------------------------------------------------------------
# 1. Dockerfile & .dockerignore validation
# ---------------------------------------------------------------------------


def test_dockerfile_multistage_non_root_healthcheck_and_no_secrets() -> None:
    dockerfile = (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8")

    # Multi-stage Python 3.13 build
    assert re.search(r"^FROM\s+python:3\.13\.\d+-slim-bookworm\s+AS\s+builder$", dockerfile, re.M)
    assert re.search(r"^FROM\s+python:3\.13\.\d+-slim-bookworm\s+AS\s+runtime$", dockerfile, re.M)

    # Dedicated non-root user & group
    assert "useradd" in dockerfile
    assert re.search(r"^USER\s+appuser:appgroup$", dockerfile, re.M)
    assert not re.search(r"^USER\s+(root|0(:0)?)$", dockerfile, re.M)

    # Reliable exec-form uvicorn command without --reload (exclude indented HEALTHCHECK CMD)
    cmd_lines = [ln for ln in dockerfile.splitlines() if ln.startswith("CMD ")]
    assert len(cmd_lines) == 1
    assert cmd_lines[0].startswith('CMD ["uvicorn"')
    assert "--reload" not in cmd_lines[0]
    assert "--no-server-header" in cmd_lines[0]

    # Healthcheck probing existing /health endpoint using Python stdlib (no curl binary)
    non_comment = "\n".join(
        ln for ln in dockerfile.splitlines() if not ln.lstrip().startswith("#")
    )
    assert "HEALTHCHECK" in non_comment
    assert "/health" in non_comment
    assert "curl" not in non_comment

    # No baked-in secrets or env vars
    for forbidden in ("DATABASE_URL=", "GEMINI_API_KEY=", "AGENT_SECRET_ENCRYPTION_KEY=", "REDIS_PASSWORD="):
        assert forbidden not in non_comment


def test_dockerignore_excludes_secrets_and_preserves_runtime_files() -> None:
    for path in (BACKEND_DIR / ".dockerignore", REPO_ROOT / ".dockerignore"):
        assert path.is_file(), f"Missing {path}"
        lines = {
            ln.strip()
            for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        }
        for pattern in (".env", ".env.*", ".venv/", "__pycache__/", ".pytest_cache/", ".git/", "*.pem", "*.key"):
            assert pattern in lines, f"{path} missing ignore pattern {pattern}"

    backend_ignore = (BACKEND_DIR / ".dockerignore").read_text(encoding="utf-8")
    for required in ("app/", "alembic/", "alembic.ini", "requirements.txt", "scripts/"):
        assert f"\n{required}\n" not in f"\n{backend_ignore}\n"


# ---------------------------------------------------------------------------
# 2. Dependency pinning & distribution consistency
# ---------------------------------------------------------------------------


def test_requirements_pins_direct_imports_without_duplicates() -> None:
    req_path = BACKEND_DIR / "requirements.txt"
    seen: dict[str, str] = {}
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        assert "==" in line, f"Expected exact pin in requirements.txt: {line}"
        name_part, version = line.split("==", 1)
        dist = re.sub(r"\[.*\]$", "", name_part).strip().lower().replace("_", "-")
        assert dist not in seen, f"Duplicate dependency declaration: {dist}"
        seen[dist] = version.strip()

    installed = {
        d.metadata["Name"].lower().replace("_", "-"): d.version
        for d in importlib_metadata.distributions()
    }
    expected_direct = {
        "anyio",
        "cryptography",
        "httpx2",
        "psycopg-pool",
        "starlette",
        "typing-extensions",
        "mcp",
        "fastapi",
        "sqlalchemy",
        "alembic",
    }
    for pkg in expected_direct:
        assert pkg in seen, f"Directly imported package {pkg!r} must be pinned in requirements.txt"
        assert pkg in installed, f"Package {pkg!r} not installed"
        assert seen[pkg] == installed[pkg], (
            f"Pin mismatch for {pkg}: requirements.txt={seen[pkg]}, installed={installed[pkg]}"
        )


# ---------------------------------------------------------------------------
# 3. Docker Compose (dev + prod) & Caddy reverse-proxy validation
# ---------------------------------------------------------------------------


def test_dev_compose_preserves_persistent_postgres_volume() -> None:
    dev = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "postgres" in dev["services"]
    pg = dev["services"]["postgres"]
    assert pg["container_name"] == "twiggy-genie-postgres"
    assert pg["image"] == "postgres:16-alpine"
    assert "healthcheck" in pg
    assert dev["volumes"]["postgres_data"]["name"] == "twiggy-genie-postgres-data"


def test_prod_compose_security_isolation_and_no_embedded_secrets() -> None:
    raw = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    prod = yaml.safe_load(raw)
    services = prod["services"]

    assert set(services.keys()) == {"postgres", "redis", "backend", "web", "proxy"}

    # Internal-only services publish NO host ports.
    for internal_svc in ("postgres", "redis", "backend", "web"):
        assert "ports" not in services[internal_svc], f"{internal_svc} must not expose host ports"
        assert services[internal_svc]["networks"] == ["twiggy_internal"]

    # Internal network marked internal: true
    assert prod["networks"]["twiggy_internal"]["internal"] is True

    # Only proxy publishes 80/443 and waits for healthy web frontend
    assert set(services["proxy"]["ports"]) == {"80:80", "443:443"}
    assert services["proxy"]["depends_on"]["web"]["condition"] == "service_healthy"

    # Backend enforces safe prod env defaults, internal MCP hostname, and health-based dependency
    backend = services["backend"]
    b_env = backend["environment"]
    assert b_env["APP_ENV"] == "production"
    assert b_env["DEBUG"] == "false"
    assert b_env["ENABLE_EVAL_TOKEN_ENDPOINT"] == "false"
    assert b_env["ENABLE_LEGACY_PROFILE_CREATE"] == "false"
    assert b_env["ENABLE_ORDER_SIMULATOR"] == "false"
    assert b_env["MCP_SERVER_URL"] == "${MCP_SERVER_URL:-http://backend:8000/mcp}"
    assert b_env["MCP_ALLOWED_HOSTS"] == "${MCP_ALLOWED_HOSTS:-backend:8000}"
    assert "backend:8000" in b_env["MCP_ALLOWED_HOSTS"]
    assert backend["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert backend["read_only"] is True
    assert "no-new-privileges:true" in backend["security_opt"]
    assert "ALL" in backend["cap_drop"]
    assert "healthcheck" in backend
    assert "limits" in backend["deploy"]["resources"]

    # Web frontend service talks strictly to internal backend and exposes no NEXT_PUBLIC_ secrets
    web = services["web"]
    w_env = web["environment"]
    assert web["build"]["context"] == "./apps/web"
    assert web["depends_on"]["backend"]["condition"] == "service_healthy"
    assert w_env["NODE_ENV"] == "production"
    assert w_env["BACKEND_API_URL"] == "http://backend:8000"
    assert w_env["APP_ORIGIN"].startswith("https://${DOMAIN:?")
    assert w_env["SESSION_COOKIE_SECRET"].startswith("${SESSION_COOKIE_SECRET:?")
    assert not any(key.startswith("NEXT_PUBLIC_") for key in w_env)
    assert web["read_only"] is True
    assert "no-new-privileges:true" in web["security_opt"]
    assert "ALL" in web["cap_drop"]
    assert "healthcheck" in web
    assert "limits" in web["deploy"]["resources"]

    # Redis behind optional distributed profile with password required & no public port
    redis_svc = services["redis"]
    assert redis_svc["profiles"] == ["distributed"]
    assert "REDIS_PASSWORD" in redis_svc["environment"]
    assert "healthcheck" in redis_svc

    # Mandatory production secrets use required-variable interpolation (`:?`), never empty defaults.
    assert b_env["HIGH_VALUE_HMAC_SECRET"].startswith("${HIGH_VALUE_HMAC_SECRET:?")
    assert b_env["AGENT_SECRET_ENCRYPTION_KEY"].startswith("${AGENT_SECRET_ENCRYPTION_KEY:?")
    assert b_env["HIGH_VALUE_HMAC_PREVIOUS_SECRET"] == "${HIGH_VALUE_HMAC_PREVIOUS_SECRET:-}"

    # No hardcoded literal passwords/API keys
    assert "replace-with" not in raw.lower()
    assert "AIza" not in raw


def test_frontend_dockerfile_and_dockerignore_hygiene() -> None:
    dockerfile = (REPO_ROOT / "apps" / "web" / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (REPO_ROOT / "apps" / "web" / ".dockerignore").read_text(encoding="utf-8")

    assert "node:24.15.0-alpine" in dockerfile
    assert "AS deps" in dockerfile and "AS builder" in dockerfile and "AS runner" in dockerfile
    assert "npm ci" in dockerfile
    assert ".next/standalone" in dockerfile
    assert ".next/static" in dockerfile
    assert "USER nextjs:nodejs" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert ".env" not in dockerfile.replace(".env.local", "") or "Never bake" in dockerfile
    for ignored in (".env", ".env.*", "node_modules/", ".next/", "src/**/*.test.ts"):
        assert ignored in dockerignore


def test_caddyfile_tls_hsts_bff_routing_and_chat_timeouts() -> None:
    caddy = (REPO_ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "Strict-Transport-Security" in caddy
    assert "X-Content-Type-Options" in caddy
    assert "X-Frame-Options" in caddy
    assert "Referrer-Policy" in caddy
    assert "max_size 1MB" in caddy
    assert "reverse_proxy web:3000" in caddy
    assert "reverse_proxy backend:8000" not in caddy
    assert "/mcp" in caddy and 'respond "Not found" 404' in caddy
    assert "/metrics" in caddy and "/openapi.json" in caddy
    assert "path /api/chat" in caddy
    assert "response_header_timeout 75s" in caddy
    assert "X-Forwarded-Proto" in caddy
    assert "Authorization" not in caddy  # forwarded implicitly; never overwritten


# ---------------------------------------------------------------------------
# 4. CI workflow validation
# ---------------------------------------------------------------------------


def test_github_actions_ci_workflow_is_valid_and_isolated() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert wf_path.is_file()
    raw = wf_path.read_text(encoding="utf-8")
    wf = yaml.safe_load(raw)

    # PyYAML parses `on:` as boolean True unless quoted.
    triggers = wf.get("on") or wf.get(True)
    assert "push" in triggers and "pull_request" in triggers
    assert "main" in triggers["push"]["branches"]

    jobs = wf["jobs"]
    assert "backend-checks" in jobs
    assert "docker-build-check" in jobs

    check_job = jobs["backend-checks"]
    pg_service = check_job["services"]["postgres"]
    assert pg_service["image"] == "postgres:16-alpine"
    assert "--health-cmd" in pg_service["options"]

    step_runs = "\n".join(s.get("run", "") for s in check_job["steps"])
    assert "pip check" in step_runs
    assert "alembic upgrade head" in step_runs
    assert "pytest -v" in step_runs
    assert "5433" not in raw  # Must never depend on user's local PG port
    assert "twiggy-genie-postgres" not in raw
    assert "secrets." not in raw.lower()
    assert "GEMINI_API_KEY:" not in raw


# ---------------------------------------------------------------------------
# 5. Distributed Redis Rate Limiter (atomic, concurrent, fail-closed, safe logs)
# ---------------------------------------------------------------------------


class _AtomicFakeRedis:
    """Thread-safe in-memory fake implementing the Lua sliding-window contract."""

    def __init__(self, *, fail: bool = False) -> None:
        self._lock = threading.Lock()
        self._sets: dict[str, list[tuple[int, str]]] = {}
        self.fail = fail

    def register_script(self, lua_source: str):
        assert "ZREMRANGEBYSCORE" in lua_source
        assert "ZCARD" in lua_source
        assert "ZADD" in lua_source

        def _run(*, keys: list[str], args: list[Any]) -> list[int]:
            if self.fail:
                raise ConnectionError("redis://admin:TOP_SECRET_REDIS_PASS@redis:6379/0 refused")
            key = keys[0]
            now_ms, window_ms, limit, member = int(args[0]), int(args[1]), int(args[2]), str(args[3])
            cutoff = now_ms - window_ms
            with self._lock:
                entries = [e for e in self._sets.get(key, []) if e[0] > cutoff]
                if len(entries) >= limit:
                    oldest_ms = min(e[0] for e in entries)
                    retry_ms = max(1, (oldest_ms + window_ms) - now_ms)
                    self._sets[key] = entries
                    return [0, retry_ms]
                entries.append((now_ms, member))
                self._sets[key] = entries
                return [1, 0]

        return _run


def test_redis_rate_limiter_config_validation_and_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RATE_LIMIT_REDIS_URL", raising=False)

    with pytest.raises(ValidationError):
        _make_settings(
            monkeypatch,
            RATE_LIMIT_REQUIRE_DISTRIBUTED="true",
            RATE_LIMIT_BACKEND="memory",
        )
    with pytest.raises(ValidationError):
        _make_settings(
            monkeypatch,
            RATE_LIMIT_BACKEND="redis",
        )
    with pytest.raises(ValidationError):
        _make_settings(
            monkeypatch,
            RATE_LIMIT_BACKEND="redis",
            RATE_LIMIT_REDIS_URL="http://not-redis:6379",
        )
    with pytest.raises(ValidationError):
        _make_settings(
            monkeypatch,
            RATE_LIMIT_REQUIRE_DISTRIBUTED="true",
            RATE_LIMIT_ENABLED="false",
            RATE_LIMIT_BACKEND="redis",
            RATE_LIMIT_REDIS_URL="redis://:secret@redis:6379/0",
        )

    ok = _make_settings(
        monkeypatch,
        RATE_LIMIT_ENABLED="true",
        RATE_LIMIT_REQUIRE_DISTRIBUTED="true",
        RATE_LIMIT_BACKEND="redis",
        RATE_LIMIT_REDIS_URL="rediss://:my-super-secret@redis.internal:6379/0",
    )
    assert "my-super-secret" not in repr(ok)

    redacted = redact_sensitive_log_text(
        "Failed connecting to rediss://default:my-super-secret@redis.internal:6379/0"
    )
    assert "my-super-secret" not in redacted
    assert "[REDACTED]" in redacted


def test_redis_rate_limiter_shared_atomic_concurrency_and_fail_closed() -> None:
    fake_redis = _AtomicFakeRedis()
    # Two separate instances simulate two backend replicas sharing one Redis backend.
    replica_a = RedisRateLimiter(client=fake_redis, window_seconds=60)
    replica_b = RedisRateLimiter(client=fake_redis, window_seconds=60)
    assert "TOP_SECRET" not in repr(replica_a)

    barrier = threading.Barrier(10)

    def _hit(idx: int) -> bool:
        limiter = replica_a if idx % 2 == 0 else replica_b
        barrier.wait(timeout=5.0)
        allowed, retry = limiter.check(bucket="chat", client_key="10.0.0.1", limit=4)
        if not allowed:
            assert retry >= 1
        return allowed

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_hit, range(10)))

    assert sum(1 for r in results if r) == 4
    assert sum(1 for r in results if not r) == 6

    # Backend outage raises RateLimitBackendError WITHOUT leaking Redis credentials.
    fake_redis.fail = True
    with pytest.raises(RateLimitBackendError) as exc_info:
        replica_a.check(bucket="chat", client_key="10.0.0.1", limit=4)
    assert "TOP_SECRET_REDIS_PASS" not in str(exc_info.value)

    # Middleware with fail_closed=True MUST return 503 (never silently allow/fallback).
    from fastapi import FastAPI

    app = FastAPI()

    @app.post("/api/chat")
    def _chat():
        return {"ok": True}

    app.add_middleware(
        RateLimitMiddleware,
        limiter=replica_a,
        limits={"chat": 5},
        fail_closed=True,
    )
    resp = TestClient(app).post("/api/chat")
    assert resp.status_code == 503
    assert resp.json()["code"] == "RATE_LIMIT_UNAVAILABLE"

    # In-memory limiter fallback remains fully functional.
    mem = InMemoryRateLimiter(window_seconds=60)
    assert mem.check(bucket="chat", client_key="127.0.0.1", limit=1)[0] is True
    assert mem.check(bucket="chat", client_key="127.0.0.1", limit=1)[0] is False


# ---------------------------------------------------------------------------
# 6. Documentation accuracy checks
# ---------------------------------------------------------------------------


def test_docs_api_and_deployment_are_up_to_date() -> None:
    api_doc = (REPO_ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    assert "Order placement & human confirmation interrupts are deferred to Phase 6.6." not in api_doc
    assert "MCP_STATELESS_HTTP" in api_doc
    assert "ENABLE_EVAL_TOKEN_ENDPOINT" in api_doc
    assert "ENABLE_LEGACY_PROFILE_CREATE" in api_doc
    assert "RATE_LIMIT_BACKEND" in api_doc
    assert "RATE_LIMIT_REQUIRE_DISTRIBUTED" in api_doc

    # Confirm MCP authentication bullet sits inside Section 8 (before Section 9 header).
    sec8_idx = api_doc.index("## 8. Remote MCP Endpoint")
    sec9_idx = api_doc.index("## 9. Conversational Discovery")
    auth_bullet_idx = api_doc.index("Cross-user session isolation:")
    assert sec8_idx < auth_bullet_idx < sec9_idx

    deploy_doc = (REPO_ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "docker-compose.prod.yml" in deploy_doc
    assert "deploy/Caddyfile" in deploy_doc
    assert "No public production deployment" in deploy_doc
    assert "AGENT_SECRET_ENCRYPTION_KEY" in deploy_doc
