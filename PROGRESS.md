# Progress

Baseline: 4581800838f35ac8b27cee9ae57e1dae58c5cd73db33389f5bbd3c1cfc2da510

## Decisions
- FastAPI backend, SQLite persistent storage, static HTML/CSS/JS frontend, and Caddy for both TLS proxying and static serving (separate services).
- API stats shape `{"count": n}`; create returns 201, invalid URL/body 422, unknown well-formed code 404, malformed route code 422. Each successful redirect increments the count; response uses `Cache-Control: no-store` so cached redirects do not bypass counting.
- Accept absolute HTTP(S) URLs and host/path inputs; reject credentials and malformed URLs. For implicit schemes probe both concurrently, prefer HTTPS if both or neither succeed, use HTTP only when it alone succeeds. Probes use bounded DNS and direct connections to validated public IPs only, verified TLS, HEAD, and no redirect following. A 2xx/3xx status counts as available.
- Docs off by default, enabled with `ENABLE_DOCS=true`. API and docs stay on `api.<domain>`; at the user's request, shared links use the frontend origin and Caddy proxies only exact `GET /{8-character code}` paths there to the backend. API-host redirects are retained for existing links. CORS allows the configured frontend origin.
- API accepts URL strings up to 4096 characters; invalid body/code produce 422, unavailable storage 503. Backend configuration: `FRONTEND_ORIGIN`, `DATABASE_PATH`, `ENABLE_DOCS`.

## Tasks
- done 7c6597a — Gate, project tooling, and GitHub CI
- done 9095fb8 — URL validation and safe scheme selection
  - Attempt 1 rejected: normalizer is synchronous and never selects a scheme; probe owns the wrong API/returns OR; oversized status line raises; malformed edge case exceptions and time-based tests need correction.
- done d331d8b — Python API and persistent storage
- done 9d3f5b5 — Frontend and automatic clipboard copy
  - Attempt 1 rejected: CSS display grid defeats initial/updated hidden state; link display waits on clipboard; dark button contrast needs correction.
- done 6aef07a — Compose deployment and usage documentation
- done d40bfce — Milestone cleanup: consolidate API storage error handling
- done :/^docs: record final specification audit$ — Spec audit: all requirements accounted for; local gate, Compose build and isolated TLS smoke verified.
- done :/^chore: remove unused frontend placeholder$ — Remove `frontend/.gitkeep` at the user’s request.
- done 4237981 — Publish short links on the main domain while preserving the API subdomain.
- done :/^docs: record main-domain link verification$ — Audit: no gaps; local TLS smoke verified main and legacy hosts and a single hit per redirect.

## Follow-ups
- Consider replacing deprecated Starlette TestClient httpx transport in cleanup.
- Test tooling maintenance: pytest-asyncio emits a default fixture loop scope deprecation warning.
- Production ACME issuance and the hosted GitHub Actions run need a live DNS/deployment and a pushed branch, respectively; local TLS routing and the CI gate were verified.
