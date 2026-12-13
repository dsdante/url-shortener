"""Offline integration tests for shortener.app.

Everything runs against a temporary SQLite file through ``TestClient``;
only explicit-scheme URLs are submitted, so no network probe ever runs.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import shortener.app as app_module
from shortener.app import create_app
from shortener.store import StorageError, UrlStore

_CODE_RE = re.compile(r"[A-Za-z0-9]{8}")
_TARGET = "https://example.com/target"


def make_app(
    tmp_path: Path, *, enable_docs: bool = False, frontend_origin: str | None = None
) -> FastAPI:
    return create_app(
        database_path=tmp_path / "test.db",
        enable_docs=enable_docs,
        frontend_origin=frontend_origin,
    )


def create_code(client: TestClient, url: str = _TARGET) -> str:
    response = client.post("/", json={"url": url})
    assert response.status_code == 201
    return str(response.json()["code"])


# --- create ---------------------------------------------------------------


def test_create_returns_201_with_wellformed_code(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client)
        assert _CODE_RE.fullmatch(code)


def test_each_create_gets_a_new_code(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        codes = {create_code(client) for _ in range(5)}
        assert len(codes) == 5


def test_stored_url_is_the_normalized_url(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client, "HTTP://Example.COM:80/a")
        response = client.get(f"/{code}")
        assert response.status_code == 308
        assert response.headers["location"] == "http://example.com/a"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "ftp://example.com",
        "https://user:pass@example.com",
        "http://exa mple.com",
        "https://example.com:99999",
        "https://" + "a" * 8192,  # 8201 chars, over the limit
        # Hosts without internet potential (all explicit scheme: offline).
        "https://qwe/",
        "https://qwe.qwe/",
        "https://localhost/",
        "http://192.168.1.1/",
        "https://[::1]/",
    ],
)
def test_create_rejects_invalid_urls_with_422(tmp_path: Path, url: str) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        response = client.post("/", json={"url": url})
        assert response.status_code == 422
        # Validation errors are sanitized: the input is never echoed back.
        if url:
            assert url not in response.text


def test_create_rejects_malformed_json(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        response = client.post(
            "/",
            content=b'{"url": ',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422
        assert "url" not in response.json()["detail"]


@pytest.mark.parametrize("body", [b"{}", b'{"url": 123}', b'["url"]', b'"str"'])
def test_create_rejects_non_object_or_wrongly_typed_body(
    tmp_path: Path, body: bytes
) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        response = client.post(
            "/", content=body, headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 422


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "application/x-www-form-urlencoded", "application/jsonp"],
)
def test_create_rejects_non_json_media_type(tmp_path: Path, content_type: str) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        response = client.post(
            "/",
            content=b'{"url": "https://example.com"}',
            headers={"Content-Type": content_type},
        )
        assert response.status_code == 415


# --- redirect -------------------------------------------------------------


def test_redirect_status_location_and_cache(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client)
        # A repeat redirect keeps the same semantics.
        for _ in range(2):
            response = client.get(f"/{code}")
            assert response.status_code == 308
            assert response.headers["location"] == _TARGET
            assert response.headers["cache-control"] == "no-store"


def test_unknown_wellformed_code_is_404(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        assert client.get("/zzzz9999").status_code == 404
        assert client.get("/zzzz9999/stats").status_code == 404


@pytest.mark.parametrize(
    "code", ["abc", "abcdefg1!", "abcdefg123", "abcdefg-", "ABCD123"]
)
def test_invalid_codes_are_422(tmp_path: Path, code: str) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        assert client.get(f"/{code}").status_code == 422
        assert client.get(f"/{code}/stats").status_code == 422


def test_code_lookup_is_case_sensitive(tmp_path: Path) -> None:
    store = UrlStore(tmp_path / "test.db")
    store.initialize()
    assert store.insert_code("aBcDeFgH", _TARGET)
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        assert client.get("/aBcDeFgH").status_code == 308
        assert client.get("/ABCDEFGH").status_code == 404
        assert client.get("/ABCDEFGH/stats").status_code == 404
        assert client.get("/aBcDeFgH/stats").status_code == 200


def test_data_survives_app_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "test.db"
    with TestClient(
        create_app(database_path=database_path), follow_redirects=False
    ) as client:
        code = create_code(client)
        assert client.get(f"/{code}").status_code == 308
    with TestClient(
        create_app(database_path=database_path), follow_redirects=False
    ) as client:
        response = client.get(f"/{code}")
        assert response.status_code == 308
        assert response.headers["location"] == _TARGET
        # One hit before the restart, one after; stats must not count.
        assert client.get(f"/{code}/stats").json() == {"count": 2}


# --- stats ----------------------------------------------------------------


def test_stats_count_redirects_but_not_itself(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client)
        first = client.get(f"/{code}/stats")
        assert first.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        assert first.json() == {"count": 0}
        assert client.get(f"/{code}").status_code == 308
        assert client.get(f"/{code}").status_code == 308
        assert client.get(f"/{code}/stats").json() == {"count": 2}
        # Reading stats must not increment the count.
        assert client.get(f"/{code}/stats").json() == {"count": 2}


def test_concurrent_redirects_count_exactly(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client)
        store = UrlStore(tmp_path / "test.db")
        hits = 32

        def record(_: int) -> tuple[int, str]:
            result = store.record_redirect(code)
            assert result is not None
            return result

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(record, range(hits)))
        # Each atomic increment returned a distinct post-increment count,
        # i.e. 1..hits exactly once, and every reader saw the same URL.
        assert sorted(count for count, _url in results) == list(range(1, hits + 1))
        assert {url for _count, url in results} == {_TARGET}
        assert client.get(f"/{code}/stats").json() == {"count": hits}


# --- collision handling ---------------------------------------------------


def test_collision_retries_then_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        taken = create_code(client)
        generated = iter([taken, "Zz9Yy8Xx"])
        monkeypatch.setattr(app_module, "_generate_code", lambda: next(generated))
        response = client.post("/", json={"url": "https://example.com/other"})
        assert response.status_code == 201
        assert response.json()["code"] == "Zz9Yy8Xx"


def test_collision_exhaustion_returns_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        taken = create_code(client)
        monkeypatch.setattr(app_module, "_generate_code", lambda: taken)
        response = client.post("/", json={"url": "https://example.com/other"})
        assert response.status_code == 503


# --- storage failures -----------------------------------------------------


def _boom(*args: Any, **kwargs: Any) -> Any:
    raise StorageError("database operation failed")


def test_storage_failures_return_503_without_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client)
        monkeypatch.setattr(UrlStore, "record_redirect", _boom)
        response = client.get(f"/{code}")
        assert response.status_code == 503
        assert "example.com" not in response.text
        monkeypatch.setattr(UrlStore, "get_count", _boom)
        response = client.get(f"/{code}/stats")
        assert response.status_code == 503
        assert "example.com" not in response.text
        monkeypatch.setattr(UrlStore, "insert_code", _boom)
        response = client.post("/", json={"url": "https://example.com/secret"})
        assert response.status_code == 503
        assert "secret" not in response.text


# --- CORS -----------------------------------------------------------------

_FRONTEND_ORIGIN = "https://front.example"


def test_cors_allows_only_configured_origin(tmp_path: Path) -> None:
    with TestClient(
        make_app(tmp_path, frontend_origin=_FRONTEND_ORIGIN), follow_redirects=False
    ) as client:
        code = create_code(client)
        response = client.get(f"/{code}", headers={"Origin": _FRONTEND_ORIGIN})
        assert response.headers["access-control-allow-origin"] == _FRONTEND_ORIGIN
        response = client.get(f"/{code}", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in response.headers


def test_cors_preflight_allows_only_get_post_content_type(
    tmp_path: Path,
) -> None:
    with TestClient(
        make_app(tmp_path, frontend_origin=_FRONTEND_ORIGIN), follow_redirects=False
    ) as client:
        response = client.options(
            "/",
            headers={
                "Origin": _FRONTEND_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == _FRONTEND_ORIGIN
        methods = response.headers["access-control-allow-methods"]
        assert "GET" in methods and "POST" in methods
        assert (
            "content-type" in response.headers["access-control-allow-headers"].lower()
        )
        assert "access-control-allow-credentials" not in response.headers


def test_no_cors_headers_without_configured_origin(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        code = create_code(client)
        response = client.get(f"/{code}", headers={"Origin": _FRONTEND_ORIGIN})
        assert "access-control-allow-origin" not in response.headers


# --- opt-in docs ----------------------------------------------------------


def test_docs_disabled_by_default(tmp_path: Path) -> None:
    with TestClient(make_app(tmp_path), follow_redirects=False) as client:
        # Docs routes are not registered; the single-segment paths fall
        # through to GET /{code}, where they are malformed codes (422).
        assert client.get("/docs").status_code == 422
        assert client.get("/openapi.json").status_code == 422
        assert client.get("/redoc").status_code == 422


def test_docs_enabled_when_opted_in(tmp_path: Path) -> None:
    with TestClient(
        make_app(tmp_path, enable_docs=True), follow_redirects=False
    ) as client:
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200
        # ReDoc is never served, even with docs enabled.
        assert client.get("/redoc").status_code == 422


# --- environment configuration --------------------------------------------


def test_env_flag_is_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENABLE_DOCS", raising=False)
    assert app_module._env_flag("ENABLE_DOCS") is False
    monkeypatch.setenv("ENABLE_DOCS", "true")
    assert app_module._env_flag("ENABLE_DOCS") is True
    monkeypatch.setenv("ENABLE_DOCS", "false")
    assert app_module._env_flag("ENABLE_DOCS") is False
    for bad in ("1", "True", "TRUE", "yes", ""):
        monkeypatch.setenv("ENABLE_DOCS", bad)
        with pytest.raises(ValueError):
            app_module._env_flag("ENABLE_DOCS")


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "",
        "example.com",
        "ftp://front.example",
        "https://front.example/path",
        "https://front.example/?q=1",
        "https://front.example#frag",
        "https://user@front.example",
        "https://front.example\n",
        "https://*",
    ],
)
def test_invalid_origins_are_rejected(origin: str) -> None:
    with pytest.raises(ValueError):
        app_module._validate_origin(origin)


def test_valid_origins_normalize_to_scheme_host_port() -> None:
    assert (
        app_module._validate_origin("https://front.example") == "https://front.example"
    )
    assert (
        app_module._validate_origin("http://localhost:3000/") == "http://localhost:3000"
    )


def test_create_app_rejects_invalid_origin(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        create_app(database_path=tmp_path / "test.db", frontend_origin="*")
