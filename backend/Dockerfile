# Twiggy Genie Backend — Production Multi-Stage Dockerfile (Python 3.13)
# Build context: ./backend
# Never bake secrets, .env files, DATABASE_URL, or API keys into image layers.

FROM python:3.13.3-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# Install build tools needed only if any wheel requires native compilation.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt ./
RUN pip install --default-timeout=120 --retries 5 --upgrade pip==25.0.1 && \
    pip install --default-timeout=120 --retries 5 --no-cache-dir -r requirements.txt && \
    pip check


FROM python:3.13.3-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PATH="/opt/venv/bin:$PATH" \
    APP_HOME=/app \
    APP_PORT=8000

# Create dedicated non-root user and group (no login shell, fixed UID/GID).
RUN groupadd --system --gid 10001 appgroup && \
    useradd --system --uid 10001 --gid appgroup --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

# Copy isolated virtualenv from builder without build-essential/gcc.
COPY --from=builder /opt/venv /opt/venv

# Copy only required runtime files with explicit read-only ownership where possible.
COPY --chown=appuser:appgroup alembic.ini ./
COPY --chown=appuser:appgroup alembic ./alembic
COPY --chown=appuser:appgroup app ./app
COPY --chown=appuser:appgroup scripts ./scripts

# Explicit writable scratch directory for runtime temp files if needed with read-only rootfs.
RUN mkdir -p /tmp/app && chown -R appuser:appgroup /tmp/app && chmod 0750 /tmp/app

ENV TMPDIR=/tmp/app

USER appuser:appgroup

EXPOSE 8000

# Stdlib health check (avoids installing curl/wget in minimal runtime image).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request, sys; r = urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4); sys.exit(0 if r.status == 200 else 1)"]

# Exec form ensures uvicorn receives SIGTERM directly for graceful shutdown.
# No --reload in production; use --proxy-headers behind a trusted reverse proxy.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "15", "--no-server-header"]
