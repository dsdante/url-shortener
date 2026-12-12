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

## Layout

- `backend/` — Python backend (FastAPI + uvicorn), `src/shortener` package,
  `tests/` pytest suite, strict mypy and Ruff config in `pyproject.toml`.
- `frontend/` — browser UI (not yet created).
- `check.sh` — the single project gate; also run it in CI.
