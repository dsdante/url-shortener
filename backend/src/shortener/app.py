"""FastAPI application for the URL shortener.

Endpoints:

- ``POST /``           create a short code: ``{"url": "..."}`` in,
  ``{"code": "..."}`` out (201).
- ``GET /{code}``      308 redirect to the original URL; every hit counts.
- ``GET /{code}/stats``  usage count as ``{"count": n}``; never counts.

All database work runs in a worker thread so the event loop is never
blocked. Storage failures are logged with a static message and answered
with 503; validation failures never echo submitted input. Swagger/OpenAPI
are served only when explicitly enabled, and CORS allows only the single
configured frontend origin.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import string
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from shortener.store import StorageError, UrlStore
from shortener.urls import normalize_url

logger = logging.getLogger(__name__)

# Short codes are exactly 8 characters of ASCII letters (both cases) and
# digits, generated with the CSPRNG-backed ``secrets`` module.
_CODE_ALPHABET = string.ascii_letters + string.digits
_CODE_LENGTH = 8
_CODE_PATTERN = re.compile(r"[A-Za-z0-9]{8}")

# Bound the collision-retry loop. With 62**8 codes, exhausting the retries
# means the generator is broken or the table is saturated; report it rather
# than loop forever.
_MAX_CODE_ATTEMPTS = 10

# Longest accepted input URL.
_MAX_URL_LENGTH = 8192

# Hostname (optionally with port) or bracketed IPv6 literal; rejects
# wildcards, credentials, and anything else that is not a bare origin.
_ORIGIN_NETLOC_RE = re.compile(
    r"(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?)"
    r"(:[0-9]{1,5})?"
)

_JSON_MEDIA_TYPE = "application/json"


class CreateRequest(BaseModel):
    """JSON body of ``POST /``: exactly one ``url`` string."""

    url: str = Field(max_length=_MAX_URL_LENGTH)


def _generate_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))


def _validate_code(code: str) -> None:
    if not _CODE_PATTERN.fullmatch(code):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid code",
        )


def _validate_origin(origin: str) -> str:
    """Return ``origin`` as a canonical ``scheme://host[:port]``.

    Accepts a single HTTP(S) origin only: no wildcard, no path, query,
    fragment, or credentials, and no whitespace or control characters
    (which could not go into a response header safely anyway).
    Raises ``ValueError`` with a static message otherwise.
    """
    message = "FRONTEND_ORIGIN must be a single http(s) origin"
    if any(not ch.isprintable() or not ch.isascii() for ch in origin):
        raise ValueError(message)
    try:
        parts = urlsplit(origin)
    except ValueError:
        raise ValueError(message) from None
    if parts.scheme not in ("http", "https"):
        raise ValueError(message)
    # Hostnames and IPv6 literals only: this also rejects wildcards.
    if not _ORIGIN_NETLOC_RE.fullmatch(parts.netloc):
        raise ValueError(message)
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(message)
    try:
        # Validates the port range; None when no port is given.
        _ = parts.port
    except ValueError:
        raise ValueError(message) from None
    return f"{parts.scheme}://{parts.netloc}"


def _env_flag(name: str) -> bool:
    """Strict ``true``/``false`` environment flag, default ``false``."""
    value = os.environ.get(name, "false")
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError(f"{name} must be exactly 'true' or 'false'")


def _env_origin(name: str) -> str | None:
    value = os.environ.get(name)
    if not value:
        return None
    return _validate_origin(value)


def _storage_unavailable(operation: str, exc: StorageError) -> HTTPException:
    # The StorageError message is static; the URL and any input stay out.
    logger.error("storage unavailable during %s: %s", operation, exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="service unavailable",
    )


async def _validation_error_handler(_: Request, __: Exception) -> JSONResponse:
    # Registered for RequestValidationError only; typed as Exception to
    # match Starlette's handler signature. Sanitized on purpose: the
    # default handler would echo the submitted body (including URLs) and
    # raw values back to the client.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": "invalid request body"},
    )


def create_app(
    *,
    database_path: Path,
    enable_docs: bool = False,
    frontend_origin: str | None = None,
) -> FastAPI:
    """Build the shortener app against ``database_path``.

    ``enable_docs`` turns on Swagger at ``/docs`` and OpenAPI at
    ``/openapi.json`` (never ReDoc). ``frontend_origin``, when set, is the
    only origin CORS allows (GET/POST, Content-Type header, no credentials).
    """
    store = UrlStore(database_path)
    if frontend_origin is not None:
        frontend_origin = _validate_origin(frontend_origin)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            await asyncio.to_thread(store.initialize)
        except StorageError:
            logger.error("could not initialize the database schema")
            raise
        yield

    app = FastAPI(
        lifespan=lifespan,
        docs_url="/docs" if enable_docs else None,
        openapi_url="/openapi.json" if enable_docs else None,
        # Swagger only: ReDoc is never served.
        redoc_url=None,
    )
    app.add_exception_handler(RequestValidationError, _validation_error_handler)

    @app.middleware("http")
    async def require_json_for_post(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # FastAPI would otherwise hand a non-JSON body to Pydantic and
        # answer 422; the spec asks for 415 on the wrong media type.
        if request.method == "POST":
            content_type = request.headers.get("content-type", "")
            media_type = content_type.split(";", 1)[0].strip().lower()
            if media_type != _JSON_MEDIA_TYPE:
                return JSONResponse(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    content={"detail": "request body must be application/json"},
                )
        return await call_next(request)

    if frontend_origin is not None:
        # Registered after the JSON guard so it wraps everything (Starlette
        # applies the outermost middleware first for preflight handling).
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[frontend_origin],
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
            allow_credentials=False,
        )

    @app.post("/", status_code=status.HTTP_201_CREATED)
    async def create_short_url(payload: CreateRequest) -> dict[str, str]:
        try:
            url = await normalize_url(payload.url)
        except ValueError as exc:
            # normalize_url messages are static and never echo the input.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from None
        for _ in range(_MAX_CODE_ATTEMPTS):
            code = _generate_code()
            try:
                inserted = await asyncio.to_thread(store.insert_code, code, url)
            except StorageError as exc:
                raise _storage_unavailable("create", exc) from None
            if inserted:
                return {"code": code}
        # Retries exhausted: the code space is saturated or generation is
        # broken; tell the caller instead of looping forever.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="could not allocate a unique code",
        )

    @app.get("/{code}")
    async def redirect(code: str) -> RedirectResponse:
        _validate_code(code)
        try:
            result = await asyncio.to_thread(store.record_redirect, code)
        except StorageError as exc:
            raise _storage_unavailable("redirect", exc) from None
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown code"
            )
        _count, url = result
        response = RedirectResponse(url, status_code=status.HTTP_308_PERMANENT_REDIRECT)
        # Every hit is counted, so redirects must not be cached anywhere.
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/{code}/stats")
    async def stats(code: str) -> Response:
        _validate_code(code)
        try:
            count = await asyncio.to_thread(store.get_count, code)
        except StorageError as exc:
            raise _storage_unavailable("stats", exc) from None
        if count is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown code"
            )
        return JSONResponse({"count": count}, headers={"Cache-Control": "no-store"})

    return app


# Module-level app for ``uvicorn shortener.app:app``. The database file is
# created on first use (lifespan), not at import time.
app = create_app(
    database_path=Path(os.environ.get("DATABASE_PATH", "shortener.db")),
    enable_docs=_env_flag("ENABLE_DOCS"),
    frontend_origin=_env_origin("FRONTEND_ORIGIN"),
)
