# URL shortener

A simple URL shortening web service: FastAPI backend (Python 3.13), static HTML/CSS/vanilla
JS frontend, deployed with Docker Compose behind Caddy (see `SPEC.md`).

## Setup

Requirements: [uv](https://docs.astral.sh/uv/) (manages Python 3.13) and Node 22 with npm.

```sh
uv sync --locked        # installs Python runtime + dev dependencies from uv.lock
npm ci         # installs Node dev tooling from package-lock.json
```

## Run the API locally

```sh
uv run uvicorn backend.app:app_from_env --factory
```

The app reads three environment variables:

- `DATABASE_PATH` — SQLite file location (default `data/links.sqlite3`)
- `FRONTEND_ORIGIN` — exact `http(s)://host` origin allowed via CORS; unset disables CORS
- `ENABLE_DOCS` — `true` serves Swagger at `/docs` and the schema at `/openapi.json`;
  default `false`

## Frontend

A single static page (`frontend/index.html`) with no external assets or frameworks:

- A responsive one-page form with a labeled text input (`inputmode=url`, capped at 4096
  characters) and a placeholder example; schemeless addresses like `example.com/path` work.
- Pending and error states are announced through an `aria-live` status region, errors stay
  readable, and user input is never rendered as HTML.
- The short link is shown as selectable text with a manual **Copy** button as fallback. It is
  revealed immediately — the automatic clipboard attempt starts in the background and its
  outcome message arrives separately, so a hanging permission prompt never delays the result.
  Clipboard denial or unavailability never hides the link; the outcome message tells the user
  to retry.
- The page passes its own origin (`window.location.origin`) to the shared
  submission module as `siteOrigin`; generated short links are built on that
  public origin (`https://<DOMAIN>/{code}`), while API requests go to the
  `api.`-prefixed origin derived from it (protocol and port preserved).

## Deployment

Three services defined in `compose.yaml`:

- `proxy` — pinned `caddy:2.10.2-alpine`; the only service publishing ports
  (80/TCP and 443/TCP). It terminates TLS automatically via ACME, serves the
  frontend at `https://<DOMAIN>`, and routes `https://api.<DOMAIN>` to the
  backend with bounded proxy timeouts and a 64KB request-body cap. On the main
  hostname it additionally proxies exact `GET /{8-character code}` paths to the
  backend, so shared links `https://<DOMAIN>/{code}` resolve with the same 308
  redirect (and count once); everything else on the main hostname stays with
  the frontend.
- `frontend` — static assets served by Caddy on port 80 inside the network;
  never published directly.
- `backend` — the FastAPI app on port 8000 inside the network; never published
  directly. It keeps outbound network access for URL scheme probing.

### Steps

1. Configure the environment:

   ```sh
   cp .env.example .env
   ```

   Replace `example.com` in `.env` with your lowercase domain name (no scheme
   or port). `DOMAIN` is required. Set
   `ENABLE_DOCS=true` to serve the Swagger UI at
   `https://api.<DOMAIN>/docs`. It is git-ignored and never baked into images;
   the root `.dockerignore` allowlists only the backend build inputs.

2. Point DNS at the host: A/AAAA records for both `<DOMAIN>` and
   `api.<DOMAIN>`. Caddy needs both names to resolve here before it can issue
   certificates.

3. Start the stack:

   ```sh
   docker compose up -d --build
   ```

   The frontend is then at `https://<DOMAIN>` and the API at
   `https://api.<DOMAIN>`; HTTP requests are redirected to HTTPS automatically.

### Persistence

Two named volumes hold state: `backend_data` (mounted at `/data`, holding
`links.sqlite3`) and `caddy_data` (ACME certificates and account keys). They
survive container recreation; `docker compose down -v` is what destroys them.

## Using the API

```sh
# Create a short link — 201 Created
curl -sS -X POST https://api.example.com/ \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com/some/page"}'
# => {"code":"AbCd1234"}

# Inspect the GET redirect — 308 Permanent Redirect with Location: <original URL>
# The code works on the main hostname (the shared link form) and, for
# compatibility, on the API hostname too.
curl -sS -i https://example.com/AbCd1234
curl -sS -i https://api.example.com/AbCd1234

# Usage count — 200 OK with {"count": n} (Cache-Control: no-store)
curl -sS https://api.example.com/AbCd1234/stats
```

Status codes: `201` created; `308` redirect; `200` stats; `404` unknown
well-formed code; `422` invalid URL, invalid body, or malformed code; `413`
request body larger than the proxy's 64KB cap; `503` storage unavailable.

### URL scheme policy

Absolute `http://`/`https://` URLs are validated and normalized without probing. Schemeless input like
`example.com/path` is probed for both schemes concurrently (10s timeout each):
`https://` wins if it returns a 2xx/3xx response or if neither scheme does;
`http://` is used only when HTTP alone does. Probing is public-only — DNS results and literals are filtered
to public unicast addresses, so private, loopback, link-local, and reserved
ranges are rejected (the service never probes internal networks). Probes use
verified TLS, `HEAD`, and never follow redirects.

## Quality gate

```sh
./check.sh
```

Runs Ruff format/lint, strict mypy, pytest, Prettier check, ESLint, TypeScript checkJs, and the
`node:test` suite. It buffers successful output and prints only failures. Each step has a
subprocess timeout (`STEP_TIMEOUT`, default 300s). GitHub CI runs the same gate on every push
and pull request (`.github/workflows/ci.yml`).

## Layout

- `backend/` — FastAPI backend package (Python): `app.py` (routes and app factory),
  `store.py` (SQLite persistence), `urls.py` (URL normalization), `probe.py` (scheme probing);
  `Dockerfile` builds the nonroot runtime image
- `frontend/` — static web assets (HTML/CSS/vanilla JS): `index.html` (page),
  `styles.css` (responsive styling), `app.js` (DOM wiring), `shorten.js`
  (browser-independent submission/clipboard logic covered by node tests);
  `Dockerfile` + `Caddyfile` serve them on port 80 inside the network
- `proxy/` — `Caddyfile` for the edge proxy (vhosts, TLS, short-link routing on the
  main hostname, proxy timeouts, body cap)
- `compose.yaml` — the three-service deployment; `.env.example` documents its variables
- `tests/` — Python tests (pytest), including offline deployment wiring checks
- `tests/frontend/` — JavaScript tests (native `node:test`)
- `pyproject.toml` — Python dependencies and tool config (Ruff, mypy, pytest)
- `package.json` / `tsconfig.json` / `eslint.config.mjs` — Node dev tooling config
- `.dockerignore` — allowlist for the backend build context (repo root)
- `.github/workflows/ci.yml` — CI running `./check.sh`
