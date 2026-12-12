#!/usr/bin/env bash
# Project gate: formatting, lint, type checks, and tests.
# Prints nothing on success; on failure prints the failing step and its output.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$ROOT/backend"
failures=0

run_step() {
    local name="$1"
    shift
    local output
    if output="$("$@" 2>&1)"; then
        return 0
    fi
    failures=$((failures + 1))
    printf 'FAIL %s\n%s\n\n' "$name" "$output"
}

run_step "ruff format --check" uv run --locked --directory "$BACKEND" ruff format --check .
run_step "ruff lint" uv run --locked --directory "$BACKEND" ruff check .
run_step "mypy" uv run --locked --directory "$BACKEND" mypy
run_step "pytest" uv run --locked --directory "$BACKEND" pytest -q

# Frontend suite, once a frontend exists.
if [ -f "$ROOT/frontend/package.json" ]; then
    run_step "frontend tests" npm --prefix "$ROOT/frontend" test --silent
fi

if [ "$failures" -gt 0 ]; then
    printf '%d check(s) failed\n' "$failures"
    exit 1
fi
