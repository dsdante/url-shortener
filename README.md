# URL shortener

A simple URL shortening web service: FastAPI backend (Python 3.13), static HTML/CSS/vanilla
JS frontend, deployed with Docker Compose behind Caddy (see `SPEC.md`).

## Setup

Requirements: [uv](https://docs.astral.sh/uv/) (manages Python 3.13) and Node 22 with npm.

```sh
uv sync --locked        # installs Python runtime + dev dependencies from uv.lock
npm ci         # installs Node dev tooling from package-lock.json
```

## Quality gate

```sh
./check.sh
```

Runs Ruff format/lint, strict mypy, pytest, Prettier check, ESLint, TypeScript checkJs, and the
`node:test` suite. It buffers successful output and prints only failures. Each step has a
subprocess timeout (`STEP_TIMEOUT`, default 300s). GitHub CI runs the same gate on every push
and pull request (`.github/workflows/ci.yml`).

## Layout

- `backend/` — FastAPI backend package (Python)
- `frontend/` — static web assets (HTML/CSS/vanilla JS)
- `tests/` — Python tests (pytest)
- `tests/frontend/` — JavaScript tests (native `node:test`)
- `pyproject.toml` — Python dependencies and tool config (Ruff, mypy, pytest)
- `package.json` / `tsconfig.json` / `eslint.config.mjs` — Node dev tooling config
- `.github/workflows/ci.yml` — CI running `./check.sh`
