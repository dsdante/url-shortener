#!/usr/bin/env bash
# Quality gate: formatting, lint, typechecks, and tests.
# Prints nothing on success; on the first failing step prints its output and exits non-zero.
# Setup is explicit and separate: uv sync && npm ci (CI performs it before calling this).
set -u

STEP_TIMEOUT="${STEP_TIMEOUT:-300}"

fail() {
  printf '%s\n' "$1" >&2
  exit 1
}

step() {
  local name="$1"
  shift
  local output status
  output="$(timeout "$STEP_TIMEOUT" "$@" 2>&1)"
  status=$?
  if [ "$status" -ne 0 ]; then
    fail "FAIL: $name (exit $status)
$output"
  fi
}

[ -d .venv ] || fail ".venv missing; run setup first: uv sync && npm ci"
[ -d node_modules ] || fail "node_modules missing; run setup first: uv sync && npm ci"

step "ruff format" .venv/bin/ruff format --check .
step "ruff lint" .venv/bin/ruff check .
step "mypy" .venv/bin/mypy
step "pytest" .venv/bin/pytest -q
step "prettier" ./node_modules/.bin/prettier --check .
step "eslint" ./node_modules/.bin/eslint .
step "tsc" ./node_modules/.bin/tsc --noEmit
step "node tests" node --test "tests/**/*.test.mjs"