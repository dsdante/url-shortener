# URL shortener

A simple URL shortening web service (see `SPEC.md`).

## Setup

- Python 3.13+ with [uv](https://docs.astral.sh/uv/) for the backend.
- Node 22+ with npm for the frontend (once it exists).

Dependencies are pinned in `backend/uv.lock`; `uv run --locked` syncs them.

## Usage

Run the whole gate (formatting, lint, types, tests):

```sh
./check.sh
```

It prints nothing on success; on failure it prints the failing step and its
output, then exits non-zero.

### Running the backend API

From `backend/`:

```sh
uv run --locked uvicorn shortener.app:app --host 127.0.0.1 --port 8000
```

The database file is created on first use. Environment configuration:

| Variable          | Default        | Meaning                                              |
| ----------------- | -------------- | ---------------------------------------------------- |
| `DATABASE_PATH`   | `shortener.db` | SQLite database file path.                           |
| `ENABLE_DOCS`     | `false`        | Exactly `true`/`false`; serves Swagger at `/docs`.  |
| `FRONTEND_ORIGIN` | unset          | Single `http(s)` origin allowed by CORS (no `*`).   |

Endpoints:

- `POST /` — JSON body `{"url": "..."}` (max 8192 chars). Returns `201`
  with `{"code": "........"}` (8 ASCII letters/digits). Invalid URL format
  or malformed JSON: `422`; non-JSON media type: `415`. Validation errors
  never echo the submitted input.
- `GET /{code}` — `308` redirect to the original URL with
  `Cache-Control: no-store`; every hit counts. Malformed code: `422`,
  unknown code: `404`.
- `GET /{code}/stats` — `200` `{"count": n}` with `Cache-Control:
  no-store`; reading stats never counts a hit.

Storage failures are logged and answered with `503` without leaking URLs or
database internals. When `ENABLE_DOCS=true`, Swagger is served at `/docs`
and the OpenAPI schema at `/openapi.json`; ReDoc is never served.

## Layout

- `backend/` — Python backend (FastAPI + uvicorn), `src/shortener` package,
  `tests/` pytest suite, strict mypy and Ruff config in `pyproject.toml`.
- `frontend/` — browser UI (not yet created).
- `check.sh` — the single project gate; also run it in CI.

### Backend modules

- `shortener.urls` — `normalize_url(value, *, probe=...)`: validates and
  normalizes an input URL. Accepts absolute `http`/`https` URLs (never
  probed) and schemeless `host[:port][/path][?query][#fragment]`
  references: on ports 80/443 both schemes are probed concurrently
  (HTTPS preferred), other ports are not probed and normalize to HTTPS.
  Raises `ValueError` with static, input-free messages for anything else
  (other schemes, relative paths, userinfo, whitespace/control characters,
  bad ports, bad hosts, malformed escapes).
- `shortener.probe` — `probe_url(url)`: internal reachability probe for
  already-validated URLs on ports 80/443. Resolves the host once (as an
  absolute DNS name; IP literals are parsed locally), contacts only public
  unicast addresses (pinned to the exact canonical numeric address), sends
  a single read-only `HEAD` request, verifies TLS for `https` against the
  original hostname (SNI, default trust store), and never follows
  redirects. Ordinary failures (DNS, TCP, TLS, protocol, timeout) are
  reported as `False`; programming errors propagate.
- `shortener.store` — `UrlStore`: SQLite persistence (schema init, code
  insert with collision detection, atomic `UPDATE ... RETURNING` redirect
  counting, stats reads). One short-lived connection per operation with a
  busy timeout, parameterized SQL, case-sensitive codes. SQLite failures
  raise `StorageError` with a static, input-free message.
- `shortener.app` — `create_app(*, database_path, enable_docs=False,
  frontend_origin=None) -> FastAPI` and the module-level `app` built from
  the environment variables above. Routes, validation semantics, CORS,
  and the opt-in docs toggle live here; all database work runs in worker
  threads so the event loop is never blocked.

## Probe limitations

- Resolution uses the OS resolver (`loop.getaddrinfo`) with the host as an
  absolute DNS name (trailing dot appended for non-literal hosts), so host
  `search` domains do not apply; IP literals bypass the resolver entirely.
  The result set is then filtered to public unicast IPv4/IPv6: loopback,
  private, link-local, CGNAT, multicast, reserved, 6to4/NAT64 transition
  space, IPv4-mapped IPv6, ORCHID (`2001:20::/28`), and 6bone (`3ffe::/16`)
  are all excluded.
- Schemeless port policy: ports 80 and 443 probe both schemes concurrently
  on that port (HTTPS wins if both answer); any other explicit port is not
  probed and is assumed HTTPS.
- IDNA conversion uses Python's built-in `idna` codec; exotic Unicode
  labels it rejects are reported as invalid hosts.
- A probe treats any HTTP/1.x status 200–599 as "available" and never
  follows redirects; the URL fragment is never sent on the wire, and only
  ports 80/443 are contacted.
