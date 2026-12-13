#!/usr/bin/env bash
# End-to-end smoke test of the Docker Compose deployment over local HTTPS.
#
# Runs the stack in a throwaway Compose project (unique name, own env file,
# own override) with DOMAIN=shortener.localhost, so Caddy serves certificates
# from its own internal CA. The script extracts that CA's root certificate and
# hands it to curl with --cacert (never --insecure). The proxy is published
# loopback-only on a random host port via a !override file, so it cannot
# collide with an existing deployment. Everything stays local: no public DNS,
# no ACME, no external traffic. Containers and volumes created by the run are
# removed on exit.
#
# Requirements: Docker + Compose (v2, with !override merge-key support), and
# network access to PyPI and ghcr.io for the first build (uv and locked
# runtime dependencies); base images python:3.13-slim and caddy:2.10.2-alpine
# are pulled if not cached.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

DOMAIN=shortener.localhost
WORK="$(mktemp -d "${TMPDIR:-/tmp}/urlshort-smoke-XXXXXX")"
# Unique, lowercase project name derived from the random mktemp directory, so
# this run can never be confused with — or touch — an existing project.
PROJECT="$(basename "$WORK" | tr '[:upper:]' '[:lower:]')"
ENV_FILE="$WORK/env"
printf 'DOMAIN=%s\nENABLE_DOCS=false\n' "$DOMAIN" > "$ENV_FILE"

# Smoke-only override: publish the proxy on a random loopback port instead of
# 80/443, so the smoke never conflicts with a real deployment.
OVERRIDE_FILE="$WORK/override.yaml"
cat > "$OVERRIDE_FILE" <<'EOF'
services:
  proxy:
    ports: !override
      - "127.0.0.1::443"
EOF

# Every Compose interaction (including cleanup) uses this one definition:
# explicit project name, explicit files and env file, and inherited DOMAIN /
# ENABLE_DOCS / COMPOSE_* settings stripped so they cannot leak in. Kept as an
# array so `timeout` can invoke it (it cannot call shell functions).
COMPOSE=(env -u DOMAIN -u ENABLE_DOCS \
    -u COMPOSE_FILE -u COMPOSE_ENV_FILES -u COMPOSE_PROJECT_NAME \
    -u COMPOSE_PROFILES \
    docker compose \
    --project-name "$PROJECT" \
    --project-directory "$ROOT" \
    --env-file "$ENV_FILE" \
    -f "$ROOT/compose.yaml" -f "$OVERRIDE_FILE")

timeout_compose() {
    local budget="$1"
    shift
    timeout "$budget" "${COMPOSE[@]}" "$@"
}

fail() { printf 'FAIL %s\n' "$1" >&2; exit 1; }
pass() { printf 'ok %s\n' "$1"; }

cleanup() {
    local rc=$?
    trap - EXIT
    # down needs the env file (DOMAIN interpolation), so remove it last.
    if ! timeout_compose 120 down --volumes --remove-orphans --rmi local \
        > "$WORK/down.log" 2>&1; then
        printf 'FAIL smoke cleanup (project %s); output:\n' \
            "$PROJECT" >&2
        cat "$WORK/down.log" >&2
        printf 'Retry cleanup with:' >&2
        printf ' %q' "${COMPOSE[@]}" down --volumes --remove-orphans --rmi local >&2
        printf '\n' >&2
        if [ "$rc" -eq 0 ]; then rc=1; fi
        exit "$rc"
    fi
    rm -rf "$WORK"
    exit "$rc"
}
trap cleanup EXIT

# Validate the proxy configuration before building anything; surface the
# validation output on failure.
if ! timeout_compose 60 run --rm --no-deps proxy \
    caddy validate --config /etc/caddy/Caddyfile > "$WORK/validate.log" 2>&1
then
    cat "$WORK/validate.log" >&2
    fail "caddy validate"
fi
pass "caddy validate"

# Build and start; --wait blocks until the healthchecks pass. Build/up output
# is shown so failures are diagnosable.
if ! timeout_compose 900 up -d --wait --wait-timeout 240 --build; then
    fail "compose up --wait"
fi
pass "stack up and healthy (proxy gated on frontend and backend)"

# The published loopback port assigned to the proxy's 443.
ADDR="$(timeout_compose 30 port proxy 443)"
PORT="${ADDR##*:}"
case "$ADDR" in
    127.0.0.1:*) ;;
    *) fail "proxy not published on loopback (got $ADDR)" ;;
esac
[ "$PORT" != "$ADDR" ] && [ -n "$PORT" ] || fail "no host port for proxy 443"
pass "proxy published on $ADDR (loopback-only, ephemeral port)"

# The internal CA root cert lets curl verify Caddy's local certificates.
CA="$WORK/root.crt"
timeout_compose 30 exec -T proxy \
    cat /data/caddy/pki/authorities/local/root.crt > "$CA" \
    || fail "could not read the internal CA root certificate"

# --connect-to keeps the HTTPS host name and port in the URL (and in SNI /
# certificate verification) while connecting to the ephemeral published port.
# --noproxy '*' keeps curl off any configured HTTP proxy.
FRONT=(-sS --noproxy '*' --cacert "$CA" --max-time 15
    --connect-to "$DOMAIN:443:127.0.0.1:$PORT")
API=(-sS --noproxy '*' --cacert "$CA" --max-time 15
    --connect-to "api.$DOMAIN:443:127.0.0.1:$PORT")

# Bounded startup retry for the first request only: Caddy provisions its
# internal certificate lazily on the first TLS handshake. All later asserts
# run exactly once.
code="$(curl "${FRONT[@]}" --retry 4 --retry-all-errors --retry-max-time 20 \
    -o "$WORK/body" -w '%{http_code}' "https://$DOMAIN/")"
[ "$code" = 200 ] || fail "frontend GET /: expected 200, got ${code:-no response}"
grep -q 'URL shortener' "$WORK/body" || fail "frontend GET /: index page not served"
pass "frontend served at https://$DOMAIN"

for asset in app.js styles.css; do
    code="$(curl "${FRONT[@]}" -o /dev/null -w '%{http_code}' \
        "https://$DOMAIN/$asset")"
    [ "$code" = 200 ] || fail "frontend GET /$asset: expected 200, got $code"
done
pass "frontend assets served (/app.js, /styles.css)"

# POST returns 201 with an 8-character code. The URL carries an explicit
# https:// scheme and a delegated TLD, so the backend accepts it without
# probing the network.
code="$(curl "${API[@]}" -o "$WORK/body" -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    -d '{"url":"https://example.com/smoke"}' "https://api.$DOMAIN/")"
[ "$code" = 201 ] || fail "POST: expected 201, got $code"
CODE="$(sed -n 's/.*"code":"\([A-Za-z0-9]\{8\}\)".*/\1/p' "$WORK/body")"
[ -n "$CODE" ] || fail "POST: no 8-character code in the response"
pass "POST https://api.$DOMAIN/ -> 201, code $CODE"

# Public short links live on the frontend origin: a GET for the exact
# 8-character code there is a direct 308 to the target (Caddy routes it to
# the backend with no intermediate redirect). The API host keeps serving
# the same redirect for backwards compatibility. Every redirect hit counts;
# these are the only two.
read -r code location < <(curl "${FRONT[@]}" -o /dev/null \
    -w '%{http_code} %{redirect_url}\n' "https://$DOMAIN/$CODE")
[ "$code" = 308 ] || fail "frontend redirect: expected 308, got $code"
[ "$location" = "https://example.com/smoke" ] \
    || fail "frontend redirect: expected Location https://example.com/smoke, got $location"
pass "GET https://$DOMAIN/$CODE -> 308 with Location (frontend origin)"

read -r code location < <(curl "${API[@]}" -o /dev/null \
    -w '%{http_code} %{redirect_url}\n' "https://api.$DOMAIN/$CODE")
[ "$code" = 308 ] || fail "API redirect: expected 308, got $code"
[ "$location" = "https://example.com/smoke" ] \
    || fail "API redirect: expected Location https://example.com/smoke, got $location"
pass "GET https://api.$DOMAIN/$CODE -> 308 with Location (API origin kept)"

stats="$(curl "${API[@]}" "https://api.$DOMAIN/$CODE/stats")"
[ "$stats" = '{"count":2}' ] || fail "stats: expected {\"count\":2}, got $stats"
pass "GET /$CODE/stats -> {\"count\":2} after both redirect hits"

# Hosts without internet potential are rejected with 422. The explicit
# scheme keeps this check offline (no probing is attempted for such URLs
# anyway — the host is rejected before any probe).
code="$(curl "${API[@]}" -o /dev/null -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    -d '{"url":"https://qwe.qwe/"}' "https://api.$DOMAIN/")"
[ "$code" = 422 ] || fail "qwe.qwe POST: expected 422, got $code"
pass "POST https://qwe.qwe/ -> 422 (host without internet potential)"

# A well-formed but unknown 8-character code must 404 on the frontend origin
# (backend answers; the proxy matcher passes it through). Pick a code that is
# not the one just created, so the check can never collide with the fixture.
UNKNOWN_CODE="ZqX7W9v2"
if [ "$UNKNOWN_CODE" = "$CODE" ]; then UNKNOWN_CODE="ZqX7W9v3"; fi
code="$(curl "${FRONT[@]}" -o "$WORK/body" -w '%{http_code}' \
    "https://$DOMAIN/$UNKNOWN_CODE")"
[ "$code" = 404 ] || fail "unknown code: expected 404, got $code"
grep -Fq '"detail":"unknown code"' "$WORK/body" \
    || fail "unknown code: expected the backend's 404 response"
pass "GET https://$DOMAIN/$UNKNOWN_CODE -> 404 (well-formed unknown code)"

code="$(curl "${FRONT[@]}" -o /dev/null -w '%{http_code}' \
    "https://$DOMAIN/$CODE/stats")"
[ "$code" = 404 ] || fail "stats on frontend origin: expected 404, got $code"
pass "stats remain API-only"

# The proxy caps API request bodies at 128KB; anything larger never reaches
# the backend.
{
    printf '{"url":"https://example.invalid/x","pad":"'
    head -c 140000 /dev/zero | tr '\0' 'A'
    printf '"}'
} > "$WORK/big.json"
code="$(curl "${API[@]}" -o /dev/null -w '%{http_code}' \
    -H 'Content-Type: application/json' --data-binary @"$WORK/big.json" \
    "https://api.$DOMAIN/")"
[ "$code" = 413 ] || fail "oversized body: expected 413, got $code"
pass "POST with ~137KB body -> 413 (request_body limit)"

# Readiness regression guard: the backend healthcheck is a bare TCP connect,
# so the access log must contain no OPTIONS / 405 spam from it. Checked after
# the first proxy startup (backend guaranteed healthy by --wait) and before
# the deliberate CORS preflight below — the only OPTIONS request that should
# appear. Log capture failure is fatal, not silently skipped.
if ! backend_logs="$(timeout_compose 30 logs --no-color backend)"; then
    fail "could not read backend logs for the OPTIONS-405 check"
fi
if grep -q '"OPTIONS / HTTP/1.1" 405' <<<"$backend_logs"; then
    fail "backend log shows OPTIONS / 405 readiness spam:"
    printf '%s\n' "$backend_logs" | grep '"OPTIONS / HTTP/1.1" 405' >&2
fi
pass "backend logs show no OPTIONS / 405 readiness spam"

# Browser-style CORS preflight from the frontend origin is allowed.
headers="$(curl "${API[@]}" -D - -o /dev/null -X OPTIONS \
    -H "Origin: https://$DOMAIN" \
    -H 'Access-Control-Request-Method: POST' \
    -H 'Access-Control-Request-Headers: content-type' \
    "https://api.$DOMAIN/")"
printf '%s' "$headers" | grep -qi '^access-control-allow-origin: https://shortener.localhost' \
    || fail "CORS preflight: no access-control-allow-origin for https://$DOMAIN"
pass "CORS preflight from https://$DOMAIN allowed"

# Docs are opt-in: disabled by default. /docs then falls through to the
# /{code} route, which rejects the 4-letter "docs" as a malformed code (422).
code="$(curl "${API[@]}" -o /dev/null -w '%{http_code}' "https://api.$DOMAIN/docs")"
[ "$code" = 422 ] || fail "docs disabled: expected 422, got $code"
pass "docs disabled by default (GET /docs -> 422)"

# ENABLE_DOCS=true recreates the backend container (environment change).
# The SQLite volume must survive the recreation, and Swagger must appear.
printf 'DOMAIN=%s\nENABLE_DOCS=true\n' "$DOMAIN" > "$ENV_FILE"
if ! timeout_compose 300 up -d --wait --wait-timeout 240 backend; then
    fail "backend recreation with ENABLE_DOCS=true"
fi
stats="$(curl "${API[@]}" "https://api.$DOMAIN/$CODE/stats")"
[ "$stats" = '{"count":2}' ] \
    || fail "persistence across backend recreation: expected {\"count\":2}, got $stats"
pass "data persists across backend container recreation"

code="$(curl "${API[@]}" -o "$WORK/docs.html" -w '%{http_code}' "https://api.$DOMAIN/docs")"
[ "$code" = 200 ] || fail "docs with ENABLE_DOCS=true: expected 200, got $code"
grep -qi 'swagger' "$WORK/docs.html" || fail "/docs did not serve the Swagger UI page"
code="$(curl "${API[@]}" -o "$WORK/openapi.json" -w '%{http_code}' "https://api.$DOMAIN/openapi.json")"
[ "$code" = 200 ] || fail "openapi.json: expected 200, got $code"
grep -q '"openapi"' "$WORK/openapi.json" || fail "/openapi.json did not serve an OpenAPI schema"
pass "docs enabled with ENABLE_DOCS=true (/docs Swagger UI, /openapi.json)"

code="$(curl "${FRONT[@]}" -o /dev/null -w '%{http_code}' "https://$DOMAIN/docs")"
[ "$code" = 404 ] || fail "docs on frontend origin: expected 404, got $code"
pass "docs remain API-only"

pass "smoke test complete"
