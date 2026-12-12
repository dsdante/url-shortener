# Backend API: Python 3.13 slim, dependencies locked with uv, runs as nonroot.
FROM python:3.13-slim

# Pinned uv for reproducible, lockfile-driven installs.
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_CACHE_DIR=/tmp/uv-cache \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies before copying source so code changes reuse the layer cache.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY backend/ backend/

# Nonroot runtime user; /data is a writable mount point for the SQLite database.
RUN useradd --system --uid 10001 --home-dir /app --no-create-home app \
    && mkdir -p /data \
    && chown app:app /data

USER app

ENV PATH="/app/.venv/bin:${PATH}"

EXPOSE 8000

CMD ["uvicorn", "backend.app:app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8000"]