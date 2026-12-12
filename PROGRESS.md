# Progress

Baseline: 4581800838f35ac8b27cee9ae57e1dae58c5cd73db33389f5bbd3c1cfc2da510

## Decisions
- FastAPI backend, SQLite persistent storage, static HTML/CSS/JS frontend, and Caddy for both TLS proxying and static serving (separate services).
- API stats shape `{"count": n}`; create returns 201, invalid URL/body 422, unknown well-formed code 404, malformed route code 422. Each successful redirect increments the count; response uses `Cache-Control: no-store` so cached redirects do not bypass counting.
- Accept absolute HTTP(S) URLs and host/path inputs; reject credentials and malformed URLs. For implicit schemes probe both concurrently, prefer HTTPS if both or neither succeed, use HTTP only when it alone succeeds. Probes use bounded DNS and direct connections to validated public IPs only, verified TLS, HEAD, and no redirect following. A 2xx/3xx status counts as available.
- Docs off by default, enabled with `ENABLE_DOCS=true`; frontend constructs URLs for `api.<frontend host>`. CORS allows the configured frontend origin.

## Tasks
- done :/^chore: establish quality gate and CI$ — Gate, project tooling, and GitHub CI
- todo URL validation and safe scheme selection
- todo Python API and persistent storage
- todo Frontend and automatic clipboard copy
- todo Compose deployment and usage documentation
- todo Milestone cleanup review and spec audit

## Follow-ups
- None yet.
