"""Offline checks that the Compose deployment wires the services together.

These parse the deployment files as text only; no Docker, no network access.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


COMPOSE = _read("compose.yaml")
PROXY_CADDYFILE = _read("proxy/Caddyfile")
FRONTEND_CADDYFILE = _read("frontend/Caddyfile")
BACKEND_DOCKERFILE = _read("backend/Dockerfile")
FRONTEND_DOCKERFILE = _read("frontend/Dockerfile")
DOCKERIGNORE = _read(".dockerignore")
ENV_EXAMPLE = _read(".env.example")


def _service_blocks(text: str) -> dict[str, str]:
    """Split the ``services:`` mapping into per-service text blocks."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == "services:")
    blocks: dict[str, str] = {}
    current: str | None = None
    collected: list[str] = []
    for line in lines[start + 1 :]:
        if line and not line.startswith(" "):
            break  # next top-level key
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            if current is not None:
                blocks[current] = "\n".join(collected)
            current = match.group(1)
            collected = []
        elif current is not None:
            collected.append(line)
    if current is not None:
        blocks[current] = "\n".join(collected)
    return blocks


def _duration_seconds(text: str, directive: str) -> float:
    match = re.search(rf"{directive}\s+(\d+(?:\.\d+)?)s\b", text)
    assert match is not None, f"{directive} not configured"
    return float(match.group(1))


def _vhost_block(text: str, header: str) -> str:
    """Return a site block's body, from ``header`` to the next top-level line."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(header))
    block: list[str] = []
    for line in lines[start + 1 :]:
        if line and not line.startswith("\t"):
            break  # next top-level site block
        block.append(line)
    return "\n".join(block)


SERVICES = _service_blocks(COMPOSE)


def test_compose_defines_exactly_the_three_services() -> None:
    assert sorted(SERVICES) == ["backend", "frontend", "proxy"]


def test_only_proxy_publishes_ports() -> None:
    assert '"80:80"' in SERVICES["proxy"]
    assert '"443:443"' in SERVICES["proxy"]
    assert "ports:" not in SERVICES["frontend"]
    assert "ports:" not in SERVICES["backend"]


def test_proxy_uses_pinned_caddy_image() -> None:
    match = re.search(r"image:\s*caddy:(\d+)\.(\d+)\.(\d+)-alpine", COMPOSE)
    assert match is not None
    version = tuple(int(part) for part in match.groups())
    assert version >= (2, 10, 2)


def test_proxy_mounts_caddyfile_readonly_with_data_and_config_volumes() -> None:
    proxy = SERVICES["proxy"]
    assert "./proxy/Caddyfile:/etc/caddy/Caddyfile:ro" in proxy
    assert "caddy_data:/data" in proxy
    assert "caddy_config:/config" in proxy
    assert "caddy_data:" in COMPOSE.split("volumes:", 1)[1]
    assert "caddy_config:" in COMPOSE.split("volumes:", 1)[1]


def test_domain_is_required_and_passed_to_caddy() -> None:
    assert "${DOMAIN:?" in COMPOSE
    assert re.search(r"DOMAIN:\s*\$\{DOMAIN:\?", COMPOSE)


def test_caddyfile_routes_vhosts_to_services() -> None:
    assert re.search(r"^\{\$DOMAIN\}\s*\{", PROXY_CADDYFILE, re.MULTILINE)
    assert re.search(r"^api\.\{\$DOMAIN\}\s*\{", PROXY_CADDYFILE, re.MULTILINE)
    assert "reverse_proxy frontend:80" in PROXY_CADDYFILE
    assert "reverse_proxy backend:8000" in PROXY_CADDYFILE


def test_main_vhost_proxies_only_exact_short_codes_to_backend() -> None:
    main = _vhost_block(PROXY_CADDYFILE, "{$DOMAIN}")
    # The named matcher is GET-only and anchored to exactly 8 alphanumerics:
    # no /stats, /docs, POST, or broader prefixes reach the backend here.
    matcher = main.split("@shortLink {", 1)[1].split("\n\t}", 1)[0]
    assert "method GET" in matcher
    assert "path_regexp ^/[A-Za-z0-9]{8}$" in matcher
    # The shortLink handle precedes the catch-all handle, so exact codes win.
    shortlink, fallback = main.split("handle @shortLink {", 1)[1].split("\n\thandle {", 1)
    assert "reverse_proxy backend:8000" in shortlink
    assert "reverse_proxy frontend:80" in fallback
    assert main.count("reverse_proxy backend:8000") == 1


def test_main_vhost_shortlink_proxy_preserves_path_with_bounded_timeouts() -> None:
    main = _vhost_block(PROXY_CADDYFILE, "{$DOMAIN}")
    shortlink = main.split("handle @shortLink {", 1)[1].split("\n\thandle {", 1)[0]
    # No rewrite: the request path must reach the backend unchanged so the
    # 308 redirect and its single stats count work.
    assert "uri " not in shortlink
    assert "handle_path" not in shortlink
    assert "rewrite" not in shortlink
    assert _duration_seconds(shortlink, "dial_timeout") > 0.0
    assert _duration_seconds(shortlink, "response_header_timeout") > 0.0


def test_backend_timeout_exceeds_probe_and_storage_budget() -> None:
    # The API may spend 10s probing schemes plus a 5s DB budget per request.
    api = _vhost_block(PROXY_CADDYFILE, "api.{$DOMAIN}")
    assert _duration_seconds(api, "response_header_timeout") > 15.0
    assert _duration_seconds(api, "dial_timeout") > 0.0


def test_api_request_body_is_bounded() -> None:
    assert "request_body {" in PROXY_CADDYFILE
    assert re.search(r"max_size\s+64KB", PROXY_CADDYFILE)


def test_backend_environment_and_storage_wiring() -> None:
    backend = SERVICES["backend"]
    assert "FRONTEND_ORIGIN: https://${DOMAIN}" in backend
    assert 'ENABLE_DOCS: "${ENABLE_DOCS:-false}"' in backend
    assert "DATABASE_PATH: /data/links.sqlite3" in backend
    assert "backend_data:/data" in backend
    assert "backend_data:" in COMPOSE.split("volumes:", 1)[1]


def test_backend_dockerfile_is_locked_and_nonroot() -> None:
    assert "FROM python:3.13-slim" in BACKEND_DOCKERFILE
    assert "ghcr.io/astral-sh/uv:0.13.13" in BACKEND_DOCKERFILE
    assert "uv sync --locked --no-dev" in BACKEND_DOCKERFILE
    assert re.search(r"^USER app$", BACKEND_DOCKERFILE, re.MULTILINE)
    assert "uvicorn" in BACKEND_DOCKERFILE and "app_from_env" in BACKEND_DOCKERFILE
    assert "--factory" in BACKEND_DOCKERFILE


def test_frontend_image_serves_only_static_assets() -> None:
    assert "FROM caddy:2.10.2-alpine" in FRONTEND_DOCKERFILE
    copy_line = next(
        line for line in FRONTEND_DOCKERFILE.splitlines() if line.startswith("COPY index.html")
    )
    assert copy_line == "COPY index.html styles.css app.js shorten.js /srv/"
    assert re.search(r"^:80\s*\{", FRONTEND_CADDYFILE, re.MULTILINE)
    assert "root * /srv" in FRONTEND_CADDYFILE
    assert "file_server" in FRONTEND_CADDYFILE


def test_dockerignore_allowlists_only_backend_build_inputs() -> None:
    rules = [line for line in DOCKERIGNORE.splitlines() if line and not line.startswith("#")]
    assert rules[0] == "*"
    assert "!backend" in rules
    assert "!pyproject.toml" in rules
    assert "!uv.lock" in rules
    # Nothing may re-allow secrets or local data.
    assert not any(
        rule.lstrip("!") in {".env", "data", ".git"} for rule in rules if rule.startswith("!")
    )


def test_env_example_documents_required_variables() -> None:
    assert re.search(r"^DOMAIN=", ENV_EXAMPLE, re.MULTILINE)
    assert re.search(r"^ENABLE_DOCS=", ENV_EXAMPLE, re.MULTILINE)
