# Multi-stage Dockerfile for Stock Anomaly Monitor Live
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH="/app:/app/src"

WORKDIR /app

# Install curl for HEALTHCHECK and runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-root system user
RUN groupadd -g 10001 appuser && \
    useradd -u 10001 -g appuser -d /app -s /bin/bash appuser

# Copy requirements and install
COPY pyproject.toml requirements-live.txt /app/
RUN pip install --upgrade pip && \
    pip install -r requirements-live.txt && \
    pip install -e . --no-build-isolation --no-deps || pip install pyyaml numpy torch httpx fastapi uvicorn pydantic requests

# Copy project files
COPY configs/ /app/configs/
COPY src/ /app/src/
COPY web/ /app/web/

# Prepare runtime data directory with proper ownership
RUN mkdir -p /app/.local/live /app/artifacts/live && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://127.0.0.1:8000/health || exit 1

ENTRYPOINT ["python", "-m", "stock_monitor.live.main"]
CMD ["--mode", "live", "--shadow", "--host", "0.0.0.0", "--port", "8000"]
