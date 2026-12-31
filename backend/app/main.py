"""Twiggy Genie FastAPI application entrypoint."""

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from fastapi import Depends, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.orm import Session
from starlette.routing import Route

from app.api.auth import router as auth_router
from app.api.cart import router as cart_router
from app.api.chat import router as chat_router
from app.api.dishes import router as dishes_router
from app.api.orders import checkout_router
from app.api.orders import router as orders_router
from app.api.profiles import router as profiles_router
from app.api.restaurants import router as restaurants_router
from app.core.config import get_settings
from app.core.database import (
    check_database_connection,
    get_db,
    get_engine,
    make_db_session_provider,
)
from app.core.exceptions import DomainError
from app.core.logging_security import install_secret_log_protection
from app.core.middleware import (
    InMemoryRateLimiter,
    RateLimitMiddleware,
    RedisRateLimiter,
    RequestObservabilityMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.observability import (
    MetricsRegistry,
    configure_logging,
    set_metrics_registry,
)
from app.mcp import MCP_ENDPOINT_PATH, create_mcp_runtime

logger = logging.getLogger(__name__)


def _domain_error_status(exc: DomainError) -> int:
    if isinstance(exc, PermissionError):
        return status.HTTP_403_FORBIDDEN
    if isinstance(exc, LookupError):
        return status.HTTP_404_NOT_FOUND
    if isinstance(exc, ValueError):
        return status.HTTP_400_BAD_REQUEST
    return status.HTTP_500_INTERNAL_SERVER_ERROR


def create_app() -> FastAPI:
    """Create the FastAPI application with edge security, health probes, and MCP endpoint."""
    install_secret_log_protection()
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    metrics_registry = MetricsRegistry()
    set_metrics_registry(metrics_registry)
    if settings.app_env == "production" and not settings.mcp_stateless_http:
        logger.warning(
            "mcp_stateful_sessions_in_production",
            extra={"event": "mcp_stateful_warning"},
        )
    app_ref: dict[str, FastAPI] = {}

    session_provider = make_db_session_provider(
        lambda: app_ref["app"].dependency_overrides.get(get_db)
        if "app" in app_ref
        else None
    )
    mcp_runtime = create_mcp_runtime(
        session_provider=session_provider,
        debug=settings.debug,
        stateless_http=settings.mcp_stateless_http,
        allowed_hosts=settings.mcp_allowed_hosts,
        allowed_origins=settings.mcp_allowed_origins,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        get_settings().validate_production_secrets()
        async with mcp_runtime.session_manager.run():
            try:
                yield
            finally:
                manager = getattr(_app.state, "agent_checkpointer_manager", None)
                if manager is not None:
                    manager.close()
                    _app.state.agent_checkpointer_manager = None
                limiter = getattr(_app.state, "rate_limiter", None)
                close_limiter = getattr(limiter, "close", None)
                if callable(close_limiter):
                    close_limiter()
                if get_engine.cache_info().currsize > 0:
                    try:
                        get_engine().dispose()
                    except Exception:
                        pass

    is_prod = settings.app_env == "production"
    application = FastAPI(
        title=settings.app_name,
        debug=settings.debug,
        lifespan=lifespan,
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    app_ref["app"] = application
    application.state.mcp_runtime = mcp_runtime
    application.state.metrics_registry = metrics_registry
    application.state.agent_checkpointer_lock = threading.Lock()
    application.state.agent_checkpointer_manager = None

    # Edge security middleware (Starlette applies add_middleware in LIFO order:
    # SecurityHeaders outermost so 413/429/CORS errors still carry safe headers).
    if settings.rate_limit_enabled:
        use_redis = settings.rate_limit_backend == "redis"
        if use_redis:
            redis_url = (
                settings.rate_limit_redis_url.get_secret_value()
                if settings.rate_limit_redis_url is not None
                else None
            )
            rate_limiter = RedisRateLimiter(
                redis_url=redis_url,
                window_seconds=settings.rate_limit_window_seconds,
                key_prefix=settings.rate_limit_redis_key_prefix,
                timeout_seconds=settings.rate_limit_redis_timeout_seconds,
            )
        else:
            rate_limiter = InMemoryRateLimiter(
                window_seconds=settings.rate_limit_window_seconds
            )
        fail_closed = settings.rate_limit_require_distributed or use_redis
        application.state.rate_limiter = rate_limiter
        application.add_middleware(
            RateLimitMiddleware,
            limiter=rate_limiter,
            fail_closed=fail_closed,
            trusted_proxy_hops=settings.trusted_proxy_hops,
            metrics_registry=metrics_registry,
            limits={
                "eval_token": settings.rate_limit_eval_token_max,
                "profile_create": settings.rate_limit_profile_create_max,
                "auth": settings.rate_limit_auth_max,
                "chat": settings.rate_limit_chat_max,
                "order_write": settings.rate_limit_order_write_max,
            },
        )
    else:
        application.state.rate_limiter = None

    application.add_middleware(
        RequestSizeLimitMiddleware,
        max_bytes=settings.max_request_body_bytes,
    )
    if settings.cors_allowed_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_allowed_origins),
            allow_credentials=settings.cors_allow_credentials,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Mcp-Session-Id",
                "MCP-Protocol-Version",
                "Last-Event-ID",
                "X-Request-ID",
            ],
            expose_headers=["Mcp-Session-Id", "X-Request-ID"],
        )
    application.add_middleware(SecurityHeadersMiddleware)
    # Outermost: assign/echo X-Request-ID and record HTTP metrics for all responses (incl. 413/429/500).
    application.add_middleware(
        RequestObservabilityMiddleware,
        metrics_registry=metrics_registry,
    )

    @application.exception_handler(DomainError)
    async def domain_error_handler(
        _request: Request, exc: DomainError
    ) -> JSONResponse:
        """Standardize any unhandled DomainError into structured JSON without leaking internals."""
        return JSONResponse(
            status_code=_domain_error_status(exc),
            content={
                "detail": exc.message,
                "code": exc.code,
                "details": exc.details,
            },
        )

    @application.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        """Application liveness probe."""
        current = get_settings()
        return {
            "status": "ok",
            "service": current.app_name,
            "environment": current.app_env,
        }

    @application.get("/ready", tags=["system"])
    async def ready(db: Session = Depends(get_db)) -> JSONResponse:
        """Readiness probe checking PostgreSQL and optional Redis rate-limit backend."""
        db_ok = await anyio.to_thread.run_sync(check_database_connection, db)
        if not db_ok:
            metrics_registry.record_readiness_failure(dependency="database")
        current_settings = get_settings()
        redis_required = current_settings.rate_limit_backend == "redis"
        limiter = getattr(application.state, "rate_limiter", None)

        if redis_required:
            ping_fn = getattr(limiter, "ping", None)
            if callable(ping_fn):
                redis_ok = bool(await anyio.to_thread.run_sync(ping_fn))
            else:
                redis_ok = False
            if not redis_ok:
                metrics_registry.record_readiness_failure(dependency="redis")
            redis_status = "ok" if redis_ok else "unavailable"
        else:
            redis_ok = True
            redis_status = "not_configured"

        all_ok = db_ok and redis_ok
        payload: dict[str, str] = {
            "status": "ready" if all_ok else "not_ready",
            "database": "ok" if db_ok else "unavailable",
        }
        if redis_required:
            payload["redis"] = redis_status
        return JSONResponse(
            status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload,
        )

    @application.get("/metrics", tags=["system"])
    def metrics():
        """Expose bounded-cardinality Prometheus metrics when explicitly enabled."""
        if not get_settings().metrics_endpoint_enabled:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"detail": "Not found."},
            )
        return PlainTextResponse(
            content=metrics_registry.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    application.include_router(restaurants_router)
    application.include_router(dishes_router)
    application.include_router(profiles_router)
    application.include_router(auth_router)
    application.include_router(cart_router)
    application.include_router(checkout_router)
    application.include_router(orders_router)
    application.include_router(chat_router)

    # Mount the authenticated Streamable HTTP MCP endpoint directly at `/mcp`
    # (avoids Starlette Mount's 307 redirect from `/mcp` to `/mcp/`).
    application.router.routes.append(
        Route(
            MCP_ENDPOINT_PATH,
            endpoint=mcp_runtime.asgi_app,
            methods=["GET", "POST", "DELETE", "OPTIONS"],
        )
    )

    return application


app = create_app()
