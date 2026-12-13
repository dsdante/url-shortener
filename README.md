# URL shortener

A simple URL shortening web service (see `SPEC.md`).

## Setup

- Python 3.13+ with [uv](https://docs.astral.sh/uv/) for the backend.
- Node 22.13+ with npm for the frontend tooling and tests (ESLint 10
  requires `^20.19.0 || ^22.13.0 || >=24`; `frontend/package.json` sets
  `engines.node >= 22.13.0`).

Backend dependencies are pinned in `backend/uv.lock`; `uv run --locked` syncs
them. Frontend dev dependencies (Prettier, ESLint, TypeScript) are pinned in
`frontend/package-lock.json`; install them with `npm ci --prefix frontend`.

## Usage

Run the whole gate (formatting, lint, types, tests):

```sh
./check.sh
```

It prints nothing on success; on failure it prints the failing step and its
output, then exits non-zero.

### CI

`.github/workflows/ci.yml` runs the same gate on every push and pull request:
`./check.sh`, a `docker compose config` validation of the deployment template,
and the `./smoke.sh` end-to-end deployment test, on `ubuntu-latest` with Node
22 and uv (Python 3.13). Action refs are pinned to immutable commit SHAs.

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

### Running the frontend

The frontend is plain static files (`index.html`, `styles.css`, `app.js`)
with no build step; serve the `frontend/` directory with any static file
server. It derives the API origin from its own hostname
(`https://api.<hostname>`), so the API must be reachable there. Creation
POSTs to that API origin (browser usage is unchanged); the generated short
link, however, is rendered and copied on the page's own origin
(`${window.location.origin}/{code}`) — in the Compose deployment Caddy
routes those exact paths to the backend. No runtime configuration is read.

## Deployment (Docker Compose)

`compose.yaml` runs three services: a Caddy `proxy` (the only service that
publishes ports), a static `frontend` served by Caddy on :8080, and the
`backend` API on :8000. The proxy routes `https://api.$DOMAIN` to the
backend, capping API request bodies at 128KB. On the main domain
`https://$DOMAIN`, a named matcher selects requests that are `GET` for an
exact 8-character code path (`^/[A-Za-z0-9]{8}$`) and proxies only those to
the backend (direct 308, no intermediate redirect); everything else —
assets, `/docs`, `/stats`, other paths or methods — goes to the frontend.
Public short links therefore have the format `https://$DOMAIN/{code}`. The
API host keeps serving the same redirect for backwards compatibility: the
documented `GET /{code}` endpoint still answers with a direct 308 there, so
links of the form `https://api.$DOMAIN/{code}` keep working. TLS is
managed by Caddy automatically: Let's Encrypt/ACME for public domains, its
internal CA for local `*.localhost` names.

When updating an existing deployment to this version, rebuild the frontend
and recreate the proxy to load the new `Caddyfile`: run
`docker compose up -d --build --force-recreate`. Named volumes are preserved.

1. Point DNS for your domain (and `api.<domain>`) at the host running
   Compose. Only the proxy needs inbound traffic; ports 80, 443/tcp and
   443/udp (HTTP/3) are published, and Caddy redirects HTTP to HTTPS.
2. Copy `.env.example` to `.env` and set `DOMAIN` to the bare, lower-case
   hostname (no scheme, path, or port). Compose refuses to start without
   it. Optionally set `ENABLE_DOCS=true` to expose Swagger at
   `https://api.<DOMAIN>/docs` (off by default).
3. Start the stack:

   ```sh
   docker compose up -d --build
   ```

   The proxy starts once the frontend and backend are healthy. The frontend
   health check fetches `GET /`. The backend health check connects to
   `127.0.0.1:8000`: Uvicorn opens the port after startup, so no HTTP probe
   is needed and health checks don't add entries to the API access log.

### Persistence

Short links live in a SQLite database at `/data/shortener.db` inside a
named volume (`backend-data`), so they survive container recreation.
Caddy's certificates and configuration live in the `caddy-data` and
`caddy-config` named volumes. `docker compose down` keeps them; add `-v`
only when you mean to destroy the data.

### Local smoke test

`./smoke.sh` reproduces the whole deployment locally over HTTPS with no
public DNS or ACME. It runs the stack in a throwaway Compose project with a
unique name and its own env file (`DOMAIN=shortener.localhost`, so Caddy
serves certificates from its internal CA), publishing the proxy on a random
loopback-only host port via a `!override` file — it can never collide with a
running deployment. The script extracts that CA's root certificate and drives
curl with `--cacert` plus `--connect-to` — full certificate verification,
never `--insecure`. It checks frontend assets, the public-link redirect on
the main domain (direct 308 with the exact destination), the API host's
backwards-compatible redirect, stats/creation semantics, the 128KB body cap,
quiet backend readiness, CORS preflight, that `/docs` stays API-only, and
docs opt-in
(`ENABLE_DOCS=true` recreates the backend, exposes Swagger and OpenAPI, and
preserves data). It then removes every
container and volume it created. It needs Docker with Compose v2 (`!override`
merge-key support), the cached base images, and network access to PyPI and
ghcr.io for the first build.

```sh
./smoke.sh
```

## Layout

- `compose.yaml`, `Caddyfile`, `.env.example` — deployment: three-service
  Compose stack (proxy/frontend/backend), the public Caddy routing (main
  domain short-link matcher, body cap), and the environment template (see
  "Deployment" above).
- `backend/` — Python backend (FastAPI + uvicorn), `src/shortener` package,
  `tests/` pytest suite, strict mypy and Ruff config in `pyproject.toml`,
  runtime `Dockerfile` (+ `.dockerignore`).
- `frontend/` — browser UI: static `index.html`, `styles.css`, and the
  `app.js` ES module; offline Node tests in `tests/`; dev-only tooling
  (Prettier, ESLint, TypeScript `checkJs`) declared in `package.json`;
  static-serving `Dockerfile` and Caddyfile (+ `.dockerignore`).
- `.github/workflows/ci.yml` — GitHub Actions CI (push/pull_request): runs
  `check.sh`, validates the Compose config, and runs `smoke.sh`.
- `check.sh` — the single project gate; also run it in CI.
- `smoke.sh` — offline local HTTPS smoke test of the Docker deployment
  (runs the stack in a unique throwaway Compose project with
  `DOMAIN=shortener.localhost`, verifies routing and API semantics with curl
  against Caddy's internal CA, cleans up after).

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

### Frontend modules

- `app.js` — `deriveApiOrigin(location)` and `createShortener(deps)`. All
  dependencies (DOM elements, `fetch`, timers, clipboard, `ClipboardItem`,
  timeout, `apiOrigin`, `pageOrigin`) are injected so the module imports
  cleanly under Node and the tests can drive it with mocks. Submits the URL
  to `POST {apiOrigin}/`, validates the 8-character code, renders the short
  link on the page origin (`{pageOrigin}/{code}`) with safe DOM assignment,
  and copies it
  automatically: it prefers the synchronous `clipboard.write` with a
  promise-backed `ClipboardItem` issued inside the submit gesture, falls
  back to `writeText`, and finally to a visible Copy button. Clipboard
  results never block the form: the outcome renders and the button is
  released immediately, and stale copy updates are dropped when a newer
  submission owns the UI. Duplicate submissions are blocked while a request
  is pending; requests time out after 10 s via an `AbortController`.
- `tests/` — offline `node:test` suite (mock fetch/clipboard/DOM, fake
  timers; no network, wall clock, or sleeps) covering origin derivation,
  schemeless input, the copy workflow and its fallbacks, 422/malformed/
  HTTP/timeout/network failures, unhandled-rejection regressions, and
  duplicate-submit blocking. Run with `npm --prefix frontend test`.
- Tooling: `npm --prefix frontend run format` (Prettier), `lint` (ESLint),
  `typecheck` (`tsc` with `checkJs` on `app.js`). Dev-only; nothing here is
  needed to serve the UI.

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
