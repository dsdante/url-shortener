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
- The API origin is derived from the page location by prefixing the hostname with `api.` and
  keeping the protocol and port (`https://domain-name` → `https://api.domain-name`).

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
  `store.py` (SQLite persistence), `urls.py` (URL normalization), `probe.py` (scheme probing)
- `frontend/` — static web assets (HTML/CSS/vanilla JS): `index.html` (page),
  `styles.css` (responsive styling), `app.js` (DOM wiring), `shorten.js`
  (browser-independent submission/clipboard logic covered by node tests)
- `tests/` — Python tests (pytest)
- `tests/frontend/` — JavaScript tests (native `node:test`)
- `pyproject.toml` — Python dependencies and tool config (Ruff, mypy, pytest)
- `package.json` / `tsconfig.json` / `eslint.config.mjs` — Node dev tooling config
- `.github/workflows/ci.yml` — CI running `./check.sh`
