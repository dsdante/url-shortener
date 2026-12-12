"""Tests for the FastAPI routes and persistent SQLite storage."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend import probe, store
from backend.app import CreateRequest, app_from_env, create_app

_CODE_RE = re.compile(r"[A-Za-z0-9]{8}")
FRONTEND_ORIGIN = "https://frontend.example"


def _make_app(
    tmp_path: Path,
    *,
    database_name: str = "links.sqlite3",
    enable_docs: bool = False,
    frontend_origin: str | None = None,
) -> Any:
    return create_app(
        database_path=tmp_path / database_name,
        frontend_origin=frontend_origin,
        enable_docs=enable_docs,
    )


def _client(app: Any) -> TestClient:
    # Redirects must not be followed: the redirected URL would otherwise be
    # sent back through the same ASGI app.
    return TestClient(app, follow_redirects=False)


def _create(client: TestClient, url: str = "https://example.com/") -> str:
    response = client.post("/", json={"url": url})
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"code"}
    code = body["code"]
    assert isinstance(code, str)
    assert _CODE_RE.fullmatch(code)
    return code


def _seed(tmp_path: Path, code: str, url: str, count: int = 0) -> None:
    connection = sqlite3.connect(tmp_path / "links.sqlite3")
    try:
        connection.execute(
            "INSERT INTO links (code, url, count) VALUES (?, ?, ?)", (code, url, count)
        )
        connection.commit()
    finally:
        connection.close()


def test_create_returns_201_with_valid_code(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        code = _create(client)
        assert len(code) == 8


def test_created_code_shape_uses_letters_and_digits(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        for index in range(20):
            assert _CODE_RE.fullmatch(_create(client, f"https://example.com/{index}"))


def test_codes_are_case_sensitive(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with _client(app) as client:
        _seed(tmp_path, "AAAAAAAA", "https://upper.example/")
        response = client.get("/AAAAAAAA")
        assert response.status_code == 308
        assert response.headers["location"] == "https://upper.example/"
        assert client.get("/aaaaaaaa").status_code == 404
        assert client.get("/Aaaaaaaa").status_code == 404


def test_redirect_counts_once_and_stats_track_hits(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        code = _create(client)
        assert client.get(f"/{code}/stats").json() == {"count": 0}
        for expected in (1, 2):
            response = client.get(f"/{code}")
            assert response.status_code == 308
            assert response.headers["location"] == "https://example.com/"
            assert response.headers["cache-control"] == "no-store"
            assert client.get(f"/{code}/stats").json() == {"count": expected}
            assert client.get(f"/{code}/stats").headers["cache-control"] == "no-store"


def test_links_persist_across_app_instances(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        code = _create(client)
    # A fresh app object over the same database file keeps the link.
    with _client(_make_app(tmp_path)) as client:
        response = client.get(f"/{code}")
        assert response.status_code == 308
        assert response.headers["location"] == "https://example.com/"
        assert client.get(f"/{code}/stats").json() == {"count": 1}


def test_unknown_wellformed_code_is_404(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        assert client.get("/AbCd1234").status_code == 404
        assert client.get("/AbCd1234/stats").status_code == 404


@pytest.mark.parametrize(
    "code", ["short", "toolongcode", "has-dash!", "AbC1234", "AbCd12345", "ab cd 12"]
)
def test_malformed_codes_are_422_without_echo(tmp_path: Path, code: str) -> None:
    with _client(_make_app(tmp_path)) as client:
        response = client.get(f"/{code}")
        assert response.status_code == 422
        assert code not in response.text
        stats = client.get(f"/{code}/stats")
        assert stats.status_code == 422
        assert code not in stats.text


def test_method_not_allowed(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        code = _create(client)
        assert client.put(f"/{code}").status_code == 405
        assert client.delete(f"/{code}").status_code == 405
        assert client.post(f"/{code}").status_code == 405
        assert client.get("/").status_code == 405


@pytest.mark.parametrize(
    "payload",
    [
        b"{not json",
        b"[]",
        b'"https://example.com"',
        b"{}",
        b'{"url": }',
        b'{"url": "https://example.com", "extra": 1}',
        b'{"URL": "https://example.com"}',
        b'{"url": 5}',
        b'{"url": true}',
        b'{"url": ""}',
        b'{"url": "https://example.com/' + b"a" * 4096 + b'"}',
    ],
)
def test_malformed_bodies_are_422_without_echo(tmp_path: Path, payload: bytes) -> None:
    with _client(_make_app(tmp_path)) as client:
        response = client.post("/", content=payload, headers={"Content-Type": "application/json"})
        assert response.status_code == 422
        assert payload.decode(errors="replace") not in response.text


@pytest.mark.parametrize(
    "url",
    [
        "not a url",
        "ftp://example.com",
        "javascript:alert(1)",
        "https://user:pass@example.com/",
        "https://example.com\n",
        "https://",
        "http://exa mple.com",
    ],
)
def test_invalid_urls_are_422_without_echo(tmp_path: Path, url: str) -> None:
    with _client(_make_app(tmp_path)) as client:
        response = client.post("/", json={"url": url})
        assert response.status_code == 422
        assert url not in response.text


def _fake_probe(results: dict[str, bool], recorded: list[str]) -> Callable[[str], Any]:
    async def is_available(url: str) -> bool:
        recorded.append(url)
        return results[url]

    return is_available


def test_schemeless_input_probes_both_and_prefers_https(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(
        probe,
        "is_available",
        _fake_probe({"http://example.com": True, "https://example.com": True}, recorded),
    )
    with _client(_make_app(tmp_path)) as client:
        code = _create(client, "example.com")
        response = client.get(f"/{code}")
    assert sorted(recorded) == ["http://example.com", "https://example.com"]
    assert response.headers["location"] == "https://example.com"


def test_schemeless_input_uses_http_when_only_http_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(
        probe,
        "is_available",
        _fake_probe({"http://example.com": True, "https://example.com": False}, recorded),
    )
    with _client(_make_app(tmp_path)) as client:
        code = _create(client, "example.com")
        response = client.get(f"/{code}")
    assert recorded
    assert response.headers["location"] == "http://example.com"


def test_collision_keeps_existing_link_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "links.sqlite3"
    link_store = store.LinkStore(database)
    link_store.initialize()
    _seed(tmp_path, "AAAAAAAA", "https://first.example/", count=5)

    codes = iter(["AAAAAAAA", "BBBBBBBB"])
    monkeypatch.setattr(store, "generate_code", lambda: next(codes))
    with _client(_make_app(tmp_path)) as client:
        code = _create(client, "https://second.example/")
    assert code == "BBBBBBBB"
    connection = sqlite3.connect(database)
    try:
        row = connection.execute("SELECT url, count FROM links WHERE code = 'AAAAAAAA'").fetchone()
    finally:
        connection.close()
    assert row == ("https://first.example/", 5)


def test_exhausted_codes_give_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _client(_make_app(tmp_path)) as client:
        _seed(tmp_path, "AAAAAAAA", "https://taken.example/")
        monkeypatch.setattr(store, "generate_code", lambda: "AAAAAAAA")
        response = client.post("/", json={"url": "https://example.com/"})
    assert response.status_code == 503
    assert response.json() == {"detail": "service unavailable"}


def test_storage_errors_give_503_without_destination_in_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with _client(_make_app(tmp_path)) as client:
        code = _create(client, "https://secret-destination.example/x")
        connection = sqlite3.connect(tmp_path / "links.sqlite3")
        try:
            connection.execute("DROP TABLE links")
            connection.commit()
        finally:
            connection.close()
        with caplog.at_level("ERROR"):
            assert (
                client.post("/", json={"url": "https://secret-destination.example/x"}).status_code
                == 503
            )
            assert client.get(f"/{code}").status_code == 503
            assert client.get(f"/{code}/stats").status_code == 503
    assert "secret-destination.example" not in caplog.text
    assert caplog.text


def test_startup_fails_on_unusable_storage(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    app = create_app(database_path=blocker / "links.sqlite3")
    with (
        pytest.raises(RuntimeError, match="link storage setup failed"),
        _client(app),
    ):
        pass


def test_docs_disabled_by_default(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        # No docs routes exist, so these fall through to the code route and
        # are rejected as malformed codes.
        assert client.get("/docs").status_code == 422
        assert client.get("/openapi.json").status_code == 422
        assert client.get("/redoc").status_code == 422


def test_docs_flag_enables_swagger_and_openapi_but_not_redoc(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path, enable_docs=True)) as client:
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200
        # ReDoc is never served; with no such route the request falls
        # through to the code route and is rejected as a malformed code.
        assert client.get("/redoc").status_code == 422


def test_cors_allows_only_the_exact_frontend_origin(tmp_path: Path) -> None:
    app = _make_app(tmp_path, frontend_origin=FRONTEND_ORIGIN)
    with _client(app) as client:
        response = client.post(
            "/",
            json={"url": "https://example.com/"},
            headers={"Origin": FRONTEND_ORIGIN},
        )
        assert response.status_code == 201
        assert response.headers["access-control-allow-origin"] == FRONTEND_ORIGIN

        preflight = client.options(
            "/",
            headers={
                "Origin": FRONTEND_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == FRONTEND_ORIGIN
        assert "POST" in preflight.headers["access-control-allow-methods"]
        assert "GET" in preflight.headers["access-control-allow-methods"]
        assert "content-type" in preflight.headers["access-control-allow-headers"].lower()

        denied = client.post(
            "/", json={"url": "https://example.com/"}, headers={"Origin": "https://evil.example"}
        )
        assert "access-control-allow-origin" not in denied.headers

        bad_preflight = client.options(
            "/",
            headers={
                "Origin": FRONTEND_ORIGIN,
                "Access-Control-Request-Method": "PUT",
            },
        )
        assert bad_preflight.status_code == 400


def test_cors_disabled_without_frontend_origin(tmp_path: Path) -> None:
    with _client(_make_app(tmp_path)) as client:
        response = client.post(
            "/",
            json={"url": "https://example.com/"},
            headers={"Origin": FRONTEND_ORIGIN},
        )
        assert response.status_code == 201
        assert "access-control-allow-origin" not in response.headers


def test_app_from_env_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.delenv("FRONTEND_ORIGIN", raising=False)
    monkeypatch.delenv("ENABLE_DOCS", raising=False)
    app = app_from_env()
    assert app.docs_url is None
    assert app.openapi_url is None
    # The default database path is relative to the working directory; the app
    # only touches it during lifespan startup, which this test does not run.


def test_app_from_env_reads_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "custom.sqlite3"))
    monkeypatch.setenv("FRONTEND_ORIGIN", FRONTEND_ORIGIN)
    monkeypatch.setenv("ENABLE_DOCS", "true")
    app = app_from_env()
    assert app.docs_url == "/docs"
    assert app.openapi_url == "/openapi.json"


@pytest.mark.parametrize("value", ["TRUE", "1", "yes", ""])
def test_app_from_env_rejects_non_boolean_enable_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("ENABLE_DOCS", value)
    with pytest.raises(ValueError, match="ENABLE_DOCS"):
        app_from_env()


@pytest.mark.parametrize(
    "origin",
    [
        "frontend.example",
        "https://frontend.example/",
        "https://frontend.example/path",
        "https://user:pass@frontend.example",
        "https://*.example",
        "https://frontend.example?x=1",
        "https://frontend.example#frag",
        "https://frontend.example?",
        "https://front end.example",
        "https://frontend.example:not-a-port",
        "https://:8080",
        "ftp://frontend.example",
        "",
    ],
)
def test_app_from_env_rejects_invalid_origins(monkeypatch: pytest.MonkeyPatch, origin: str) -> None:
    monkeypatch.setenv("FRONTEND_ORIGIN", origin)
    with pytest.raises(ValueError, match="FRONTEND_ORIGIN"):
        app_from_env()


def test_create_request_model_is_strict() -> None:
    assert CreateRequest.model_config["extra"] == "forbid"
    with pytest.raises(ValueError):
        CreateRequest(url=5)  # type: ignore[arg-type]
