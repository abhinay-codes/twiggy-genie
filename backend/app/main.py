"""Twiggy Genie FastAPI entrypoint — Phase 2.5 health and readiness endpoints only."""

from fastapi import Depends, FastAPI, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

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

    return application


app = create_app()
