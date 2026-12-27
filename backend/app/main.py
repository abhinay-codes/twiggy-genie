"""Twiggy Genie FastAPI application entrypoint."""

from fastapi import Depends, FastAPI, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.auth import router as auth_router
from app.api.cart import router as cart_router
from app.api.dishes import router as dishes_router
from app.api.orders import checkout_router
from app.api.orders import router as orders_router
from app.api.profiles import router as profiles_router
from app.api.restaurants import router as restaurants_router
from app.core.config import get_settings
from app.core.database import check_database_connection, get_db


def create_app() -> FastAPI:
    """Create the FastAPI application with liveness and readiness probes."""
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        debug=settings.debug,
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
    def ready(db: Session = Depends(get_db)) -> JSONResponse:
        """Database readiness probe running a lightweight `SELECT 1` query."""
        if check_database_connection(db):
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "ready", "database": "ok"},
            )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not_ready", "database": "unavailable"},
        )

    application.include_router(restaurants_router)
    application.include_router(dishes_router)
    application.include_router(profiles_router)
    application.include_router(auth_router)
    application.include_router(cart_router)
    application.include_router(checkout_router)
    application.include_router(orders_router)

    return application


app = create_app()
