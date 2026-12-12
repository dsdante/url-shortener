"""FastAPI application for the URL shortener.

``create_app`` builds the API around an explicit SQLite database path and an
optional exact frontend origin for CORS; ``app_from_env`` wires it to the
environment for ``uvicorn backend.app:app_from_env --factory``. Short codes
are validated on every route, storage errors become generic 503s with
contextual server-side logging, and request validation errors never echo the
offending input back to the client.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .store import LinkStore, StorageError
from .urls import InvalidURL, normalize_url, parse_url

__all__ = ["app_from_env", "create_app"]

logger = logging.getLogger(__name__)

_CODE_RE = re.compile(r"[A-Za-z0-9]{8}")
_INVALID_ORIGIN = (
    "FRONTEND_ORIGIN must be an exact http(s) origin "
    "without credentials, path, query, fragment, or wildcard"
)


class CreateRequest(BaseModel):
    """Strict body for ``POST /``: exactly ``{"url": <str>}``."""

    model_config = ConfigDict(extra="forbid", strict=True)

    url: str = Field(min_length=1, max_length=4096)


class CodeResponse(BaseModel):
    """Body returned by ``POST /``."""

    code: str


def create_app(
    *,
    database_path: Path,
    frontend_origin: str | None = None,
    enable_docs: bool = False,
) -> FastAPI:
    """Build the shortener API.

    ``frontend_origin`` enables CORS for that exact origin only;
    ``enable_docs`` turns on Swagger at ``/docs`` with the OpenAPI schema at
    ``/openapi.json`` (ReDoc is never served).
    """
    if frontend_origin is not None:
        frontend_origin = _validate_origin(frontend_origin)
    store = LinkStore(database_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            await run_in_threadpool(store.initialize)
        except StorageError as exc:
            logger.error("link storage setup failed: %s", exc)
            raise RuntimeError("link storage setup failed") from exc
        yield

    app = FastAPI(
        lifespan=lifespan,
        docs_url="/docs" if enable_docs else None,
        openapi_url="/openapi.json" if enable_docs else None,
        redoc_url=None,
    )

    if frontend_origin is not None:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[frontend_origin],
            allow_methods=["POST", "GET"],
            allow_headers=["Content-Type"],
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        # Never echo the offending body, parameter, or reason back to clients.
        return JSONResponse(status_code=422, content={"detail": "invalid request"})

    @app.post("/", status_code=status.HTTP_201_CREATED)
    async def create_link(request: CreateRequest) -> CodeResponse:
        try:
            destination = await normalize_url(request.url)
        except InvalidURL as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="invalid URL",
            ) from exc
        try:
            code = await run_in_threadpool(store.create, destination)
        except StorageError as exc:
            logger.error("failed to store link: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="service unavailable",
            ) from exc
        return CodeResponse(code=code)

    @app.get("/{code}/stats")
    def stats(code: str) -> JSONResponse:
        _require_valid_code(code)
        try:
            count = store.stats(code)
        except StorageError as exc:
            logger.error("failed to read usage count: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="service unavailable",
            ) from exc
        if count is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
        return JSONResponse({"count": count}, headers={"Cache-Control": "no-store"})

    @app.get("/{code}")
    def redirect(code: str) -> Response:
        _require_valid_code(code)
        try:
            destination = store.redirect(code)
        except StorageError as exc:
            logger.error("failed to resolve link: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="service unavailable",
            ) from exc
        if destination is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
        return Response(
            status_code=status.HTTP_308_PERMANENT_REDIRECT,
            headers={
                "Location": destination,
                "Cache-Control": "no-store",
            },
        )

    return app


def app_from_env() -> FastAPI:
    """Build the API from environment variables.

    ``DATABASE_PATH`` (default ``data/links.sqlite3``), ``FRONTEND_ORIGIN``
    (unset disables CORS), and ``ENABLE_DOCS`` (default ``false``; only
    ``true``/``false`` accepted) configure the app.
    """
    database_path = Path(os.environ.get("DATABASE_PATH", "data/links.sqlite3"))
    origin = os.environ.get("FRONTEND_ORIGIN")
    return create_app(
        database_path=database_path,
        frontend_origin=origin,
        enable_docs=_env_bool("ENABLE_DOCS"),
    )


def _require_valid_code(code: str) -> None:
    if _CODE_RE.fullmatch(code) is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="malformed code"
        )


def _validate_origin(origin: str) -> str:
    if not re.fullmatch(r"https?://[!-~]+", origin):
        raise ValueError(_INVALID_ORIGIN)
    if any(marker in origin.partition("://")[2] for marker in "/?#"):
        raise ValueError(_INVALID_ORIGIN)
    try:
        parse_url(origin)
    except InvalidURL:
        raise ValueError(_INVALID_ORIGIN) from None
    return origin


def _env_bool(name: str, default: str = "false") -> bool:
    value = os.environ.get(name, default)
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError(f"{name} must be 'true' or 'false'")
