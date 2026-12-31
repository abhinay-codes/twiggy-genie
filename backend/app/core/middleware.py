"""Edge security ASGI middleware for Twiggy Genie (Phase 8.2).

Includes:
- `SecurityHeadersMiddleware`: safe baseline headers and `Cache-Control: no-store`
  on sensitive auth, profile, cart, checkout-preview, order, chat, and MCP routes.
  Does NOT set HSTS unconditionally because local dev runs plain HTTP; terminate
  TLS at a reverse proxy and emit HSTS there.
- `RequestSizeLimitMiddleware`: enforces `MAX_REQUEST_BODY_BYTES` early using
  both `Content-Length` checks and streaming byte counting (for chunked bodies).
- `InMemoryRateLimiter` + `RateLimitMiddleware`: lightweight **per-process**
  sliding-window rate limiting on sensitive endpoints. Per-process limits are
  NOT shared across multiple workers or replicas; configure distributed rate
  limiting (e.g., Redis / API gateway) for multi-replica production deployments.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import deque
from typing import Any, Protocol
from uuid import uuid4

import anyio
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.observability import (
    REQUEST_ID_HEADER,
    MetricsRegistry,
    get_metrics_registry,
    reset_request_id,
    resolve_request_id,
    resolve_route_label,
    set_request_id,
)

logger = logging.getLogger(__name__)

# Atomic sliding-window rate-limiter Lua script executed inside Redis.
# KEYS[1]: sorted-set bucket key
# ARGV[1]: current timestamp in milliseconds
# ARGV[2]: window duration in milliseconds
# ARGV[3]: maximum allowed requests within window
# ARGV[4]: unique member ID (prevents same-millisecond collision across replicas)
# Returns: {allowed (1|0), retry_after_ms}
_REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)

if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if oldest[2] then
        local oldest_ms = tonumber(oldest[2])
        retry_ms = math.max(1, (oldest_ms + window_ms) - now_ms)
    end
    redis.call('PEXPIRE', key, window_ms)
    return {0, retry_ms}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return {1, 0}
"""


class RateLimitBackendError(RuntimeError):
    """Raised when a distributed rate-limiting backend is unavailable or errors.

    Never includes Redis URLs, passwords, or raw connection strings.
    """


class RateLimiterProtocol(Protocol):
    """Common interface implemented by in-memory and Redis rate limiters."""

    def check(self, *, bucket: str, client_key: str, limit: int) -> tuple[bool, int]: ...

_SENSITIVE_PATH_PREFIXES: tuple[str, ...] = (
    "/api/eval/token",
    "/api/auth/",
    "/api/profiles",
    "/api/cart",
    "/api/checkout/",
    "/api/orders",
    "/api/chat",
    "/mcp",
    "/metrics",
)

_MAX_TRACKED_KEYS = 10_000


async def _send_json_error(
    send: Send,
    *,
    status_code: int,
    detail: str,
    code: str,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps({"detail": detail, "code": code}).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"x-content-type-options", b"nosniff"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


class SecurityHeadersMiddleware:
    """Attach safe response headers and disable caching on sensitive endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        is_sensitive = any(path.startswith(prefix) for prefix in _SENSITIVE_PATH_PREFIXES)
        is_docs_path = path.startswith(("/docs", "/redoc", "/openapi.json"))

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                existing = {name.lower() for name, _ in raw_headers}
                if b"x-content-type-options" not in existing:
                    raw_headers.append((b"x-content-type-options", b"nosniff"))
                if b"referrer-policy" not in existing:
                    raw_headers.append((b"referrer-policy", b"no-referrer"))
                if b"x-frame-options" not in existing:
                    raw_headers.append((b"x-frame-options", b"DENY"))
                if b"permissions-policy" not in existing:
                    raw_headers.append(
                        (
                            b"permissions-policy",
                            b"camera=(), microphone=(), geolocation=(), payment=()",
                        )
                    )
                if not is_docs_path and b"content-security-policy" not in existing:
                    raw_headers.append(
                        (
                            b"content-security-policy",
                            b"default-src 'none'; frame-ancestors 'none'",
                        )
                    )
                if is_sensitive:
                    if b"cache-control" not in existing:
                        raw_headers.append((b"cache-control", b"no-store"))
                    if b"pragma" not in existing:
                        raw_headers.append((b"pragma", b"no-cache"))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, _send_with_headers)


class _RequestBodyTooLarge(Exception):
    """Internal sentinel raised when streamed request body exceeds limit."""


class RequestSizeLimitMiddleware:
    """Reject oversized HTTP request bodies before expensive application processing."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers", [])
        for name, value in headers:
            if name.lower() == b"content-length":
                try:
                    content_length = int(value.decode("latin-1").strip())
                except ValueError:
                    await _send_json_error(
                        send,
                        status_code=400,
                        detail="Invalid Content-Length header.",
                        code="INVALID_CONTENT_LENGTH",
                    )
                    return
                if content_length < 0:
                    await _send_json_error(
                        send,
                        status_code=400,
                        detail="Invalid Content-Length header.",
                        code="INVALID_CONTENT_LENGTH",
                    )
                    return
                if content_length > self.max_bytes:
                    await _send_json_error(
                        send,
                        status_code=413,
                        detail="Request body exceeds the maximum allowed size.",
                        code="REQUEST_TOO_LARGE",
                    )
                    return
                break

        bytes_seen = 0
        too_large = False
        response_started = False

        async def _limited_receive() -> Message:
            nonlocal bytes_seen, too_large
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"") or b""
                bytes_seen += len(chunk)
                if bytes_seen > self.max_bytes:
                    too_large = True
                    raise _RequestBodyTooLarge()
            return message

        async def _tracking_send(message: Message) -> None:
            nonlocal response_started
            if too_large:
                # Suppress any 400 body-parse error emitted by FastAPI/Starlette
                # after `_limited_receive` aborted an oversized streamed request.
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except _RequestBodyTooLarge:
            too_large = True

        if too_large and not response_started:
            await _send_json_error(
                send,
                status_code=413,
                detail="Request body exceeds the maximum allowed size.",
                code="REQUEST_TOO_LARGE",
            )


class InMemoryRateLimiter:
    """Thread-safe **per-process** sliding-window rate limiter.

    Note: Does NOT synchronize state across multiple workers or replicas.
    """

    def __init__(self, *, window_seconds: int = 60, max_keys: int = _MAX_TRACKED_KEYS) -> None:
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = {}

    def check(self, *, bucket: str, client_key: str, limit: int) -> tuple[bool, int]:
        """Return `(allowed, retry_after_seconds)` for one request attempt."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        key = (bucket, client_key)

        with self._lock:
            if len(self._buckets) >= self.max_keys and key not in self._buckets:
                stale_keys = [
                    k for k, q in self._buckets.items() if not q or q[-1] <= cutoff
                ]
                for stale in stale_keys:
                    self._buckets.pop(stale, None)
                if len(self._buckets) >= self.max_keys:
                    oldest_key = next(iter(self._buckets))
                    self._buckets.pop(oldest_key, None)

            timestamps = self._buckets.setdefault(key, deque())
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                retry_after = max(1, math.ceil((timestamps[0] + self.window_seconds) - now))
                return False, retry_after

            timestamps.append(now)
            return True, 0

    def close(self) -> None:
        return None

    def ping(self) -> bool:
        return True


class RedisRateLimiter:
    """Shared atomic sliding-window rate limiter backed by Redis Lua scripting.

    - Safe across multiple Uvicorn workers and Kubernetes/Compose replicas.
    - Imports `redis` lazily so local development and unit tests do not require
      the Redis client library unless `RATE_LIMIT_BACKEND=redis` is enabled.
    - Never logs or exposes Redis URLs, passwords, or credentials.
    - Raises `RateLimitBackendError` on backend failures so middleware fails
      closed (`503 RATE_LIMIT_UNAVAILABLE`) instead of silently degrading to
      per-process limits.
    """

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        window_seconds: int = 60,
        key_prefix: str = "twiggy:rl",
        timeout_seconds: float = 2.0,
        client: Any | None = None,
    ) -> None:
        self.window_seconds = window_seconds
        self.key_prefix = key_prefix.strip().rstrip(":")
        self._window_ms = window_seconds * 1000
        self._owns_client = client is None

        if client is not None:
            self._client = client
        else:
            if not redis_url or not redis_url.strip():
                raise RateLimitBackendError("Redis rate-limiter URL is not configured.")
            try:
                import redis  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RateLimitBackendError(
                    "Optional dependency 'redis' is required when RATE_LIMIT_BACKEND=redis."
                ) from exc
            try:
                self._client = redis.Redis.from_url(
                    redis_url.strip(),
                    socket_connect_timeout=timeout_seconds,
                    socket_timeout=timeout_seconds,
                    decode_responses=True,
                )
            except Exception as exc:
                raise RateLimitBackendError(
                    "Failed to initialize Redis rate-limiter client."
                ) from exc

        try:
            self._script = self._client.register_script(_REDIS_SLIDING_WINDOW_LUA)
        except Exception as exc:
            self.close()
            raise RateLimitBackendError(
                "Failed to register Redis rate-limiter script."
            ) from exc

    def __repr__(self) -> str:
        return (
            f"RedisRateLimiter(window_seconds={self.window_seconds}, "
            f"key_prefix={self.key_prefix!r})"
        )

    def check(self, *, bucket: str, client_key: str, limit: int) -> tuple[bool, int]:
        """Atomically evaluate and record one request against the shared Redis window."""
        now_ms = int(time.time() * 1000)
        key = f"{self.key_prefix}:{bucket}:{client_key}"
        member = f"{now_ms}:{uuid4().hex}"
        try:
            raw_result = self._script(
                keys=[key],
                args=[now_ms, self._window_ms, int(limit), member],
            )
            allowed_flag = int(raw_result[0])
            retry_ms = int(raw_result[1])
        except Exception as exc:
            logger.warning(
                "Distributed rate-limit check failed (error_type=%s).",
                type(exc).__name__,
            )
            raise RateLimitBackendError(
                "Distributed rate-limiting backend is temporarily unavailable."
            ) from None

        if allowed_flag == 1:
            return True, 0
        retry_after = max(1, math.ceil(retry_ms / 1000.0))
        return False, retry_after

    def ping(self) -> bool:
        """Bounded Redis health probe returning False on any error (never leaks URLs/secrets)."""
        try:
            res = self._client.ping()
            return bool(res)
        except Exception as exc:
            logger.warning(
                "Redis readiness ping failed (error_type=%s).",
                type(exc).__name__,
            )
            return False

    def close(self) -> None:
        if not self._owns_client:
            return
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass


def _classify_rate_limit_bucket(method: str, path: str) -> str | None:
    if method != "POST":
        return None
    if path == "/api/eval/token":
        return "eval_token"
    if path == "/api/profiles":
        return "profile_create"
    if path.startswith("/api/auth/"):
        return "auth"
    if path == "/api/chat":
        return "chat"
    if path in ("/api/checkout/preview", "/api/orders"):
        return "order_write"
    if path.startswith("/api/orders/") and (
        path.endswith("/cancel") or path.endswith("/simulate-next")
    ):
        return "order_write"
    return None


def resolve_client_ip(scope: Scope, *, trusted_proxy_hops: int = 0) -> str:
    """Resolve client IP without trusting arbitrary `X-Forwarded-For` headers.

    When `trusted_proxy_hops == 0` (default), returns the direct socket peer IP
    (`scope["client"][0]`) and completely ignores `X-Forwarded-For`.
    When `trusted_proxy_hops > 0`, takes the entry `trusted_proxy_hops` hops
    from the right of `X-Forwarded-For` (never the spoofable leftmost value).
    """
    client = scope.get("client")
    direct_ip = str(client[0]) if client and client[0] else "unknown"
    if trusted_proxy_hops <= 0:
        return direct_ip

    xff_values = [
        value.decode("latin-1").strip()
        for name, value in scope.get("headers", [])
        if name.lower() == b"x-forwarded-for" and value.strip()
    ]
    if not xff_values:
        return direct_ip

    chain = [
        part.strip()
        for header in xff_values
        for part in header.split(",")
        if part.strip()
    ]
    if not chain:
        return direct_ip
    idx = max(0, len(chain) - trusted_proxy_hops)
    return chain[idx] or direct_ip


class RateLimitMiddleware:
    """Apply sliding-window rate limits to sensitive POST endpoints.

    Offloads synchronous `limiter.check()` calls via `anyio.to_thread.run_sync`
    so Redis stalls or timeouts never block Uvicorn's async event loop.
    When `fail_closed=True` (distributed/Redis mode), backend errors return
    `503 RATE_LIMIT_UNAVAILABLE` rather than silently falling back to per-process
    in-memory limits.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        limiter: RateLimiterProtocol,
        limits: dict[str, int],
        fail_closed: bool = False,
        trusted_proxy_hops: int = 0,
        metrics_registry: MetricsRegistry | None = None,
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.limits = dict(limits)
        self.fail_closed = fail_closed
        self.trusted_proxy_hops = max(0, int(trusted_proxy_hops))
        self.metrics_registry = metrics_registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method: str = scope.get("method", "").upper()
        path: str = scope.get("path", "")
        bucket = _classify_rate_limit_bucket(method, path)
        if bucket is None:
            await self.app(scope, receive, send)
            return

        limit = self.limits.get(bucket)
        if limit is None:
            await self.app(scope, receive, send)
            return

        client_ip = resolve_client_ip(scope, trusted_proxy_hops=self.trusted_proxy_hops)
        registry = self.metrics_registry or get_metrics_registry()
        try:
            allowed, retry_after = await anyio.to_thread.run_sync(
                lambda: self.limiter.check(
                    bucket=bucket,
                    client_key=client_ip,
                    limit=limit,
                )
            )
        except RateLimitBackendError:
            registry.record_rate_limit_event(bucket=bucket, outcome="error")
            if self.fail_closed:
                await _send_json_error(
                    send,
                    status_code=503,
                    detail="Rate limiting service temporarily unavailable.",
                    code="RATE_LIMIT_UNAVAILABLE",
                )
                return
            logger.warning("Allowing request after non-distributed rate-limiter error.")
            await self.app(scope, receive, send)
            return

        if not allowed:
            registry.record_rate_limit_event(bucket=bucket, outcome="limited")
            await _send_json_error(
                send,
                status_code=429,
                detail="Too many requests. Please try again later.",
                code="RATE_LIMITED",
                extra_headers=[(b"retry-after", str(retry_after).encode("ascii"))],
            )
            return

        registry.record_rate_limit_event(bucket=bucket, outcome="allowed")
        await self.app(scope, receive, send)



class RequestObservabilityMiddleware:
    """Assign/validate `X-Request-ID`, emit structured access logs, and record HTTP metrics.

    Must be registered outermost so error responses (`413`, `429`, `500`) still
    carry `X-Request-ID` and contribute to latency/status metrics.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        metrics_registry: MetricsRegistry | None = None,
    ) -> None:
        self.app = app
        self.metrics_registry = metrics_registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Extract single X-Request-ID header; reject duplicates by generating fresh ID.
        raw_values = [
            v.decode("latin-1")
            for k, v in scope.get("headers", [])
            if k.lower() == b"x-request-id"
        ]
        candidate = raw_values[0] if len(raw_values) == 1 else None
        request_id = resolve_request_id(candidate)
        token = set_request_id(request_id)

        state = scope.get("state")
        if isinstance(state, dict):
            state["request_id"] = request_id

        method = str(scope.get("method", "OTHER")).upper()
        status_code = 500
        response_started = False
        start_time = time.perf_counter()
        if self.metrics_registry is not None:
            self.metrics_registry.inc_in_flight()

        async def _send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message.get("status", 500))
                raw_headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-request-id"
                ]
                raw_headers.append(
                    (REQUEST_ID_HEADER.lower().encode("ascii"), request_id.encode("ascii"))
                )
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, _send_with_request_id)
        except Exception:
            status_code = 500
            logger.error(
                "unhandled_exception",
                exc_info=True,
                extra={
                    "event": "unhandled_exception",
                    "http_method": method,
                    "route": resolve_route_label(scope),
                    "status_code": 500,
                    "status_class": "5xx",
                },
            )
            if not response_started:
                await _send_json_error(
                    send,
                    status_code=500,
                    detail="Internal server error.",
                    code="INTERNAL_SERVER_ERROR",
                    extra_headers=[
                        (
                            REQUEST_ID_HEADER.lower().encode("ascii"),
                            request_id.encode("ascii"),
                        ),
                        (b"referrer-policy", b"no-referrer"),
                        (b"x-frame-options", b"DENY"),
                    ],
                )
        finally:
            duration_s = max(0.0, time.perf_counter() - start_time)
            route_label = resolve_route_label(scope)
            if self.metrics_registry is not None:
                self.metrics_registry.dec_in_flight()
                route_label = self.metrics_registry.record_http_request(
                    method=method,
                    route=route_label,
                    status_code=status_code,
                    duration_seconds=duration_s,
                )
            status_cls = f"{status_code // 100}xx" if 100 <= status_code < 600 else "other"
            logger.info(
                "http_request",
                extra={
                    "event": "http_request",
                    "http_method": method,
                    "route": route_label,
                    "status_code": status_code,
                    "status_class": status_cls,
                    "duration_ms": round(duration_s * 1000.0, 2),
                },
            )
            reset_request_id(token)
