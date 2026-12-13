# Runtime image for the shortener API.
FROM python:3.13-slim

# Pinned uv, copied from the official Astral image (no curl-to-shell).
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Install the locked runtime dependencies only (no dev group). Done before
# copying the source so dependency layers stay cacheable.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# The app runs straight from src/ via PYTHONPATH; no package build needed.
COPY src/ src/

# Non-root runtime user; /data holds the SQLite database (compose volume).
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin shortener \
    && mkdir -p /data \
    && chown shortener:shortener /data

USER shortener
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app/src \
    DATABASE_PATH=/data/shortener.db

EXPOSE 8000

# Readiness: a bare TCP connect to the listening socket. Uvicorn binds its
# socket only after the ASGI lifespan startup completes, so a successful
# connect means the app is actually serving — without putting an HTTP request
# (and a 405 access-log line) into the application log every interval.
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=5 \
    CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8000), timeout=2).close()"]

CMD ["uvicorn", "shortener.app:app", "--host", "0.0.0.0", "--port", "8000"]
