# Progress

Baseline: 301f5f48474df8a7796d9f788cdcb3f4cfe3f600254f7591a925c7caeb83478d

## Decisions
- Interpret a URL without a protocol as a host with optional port/path/query/fragment, not a relative path. Accept explicit HTTP(S) without probing; reject malformed URLs and embedded credentials.
- Probe both schemes concurrently with bounded, read-only HTTP HEAD requests; a final HTTP response shows availability. Do not follow redirects, use proxies, or connect to non-public probe addresses; pin connections to vetted DNS results and verify TLS. Fall back to HTTPS if neither responds. Only probe ports 80/443 to limit outbound connectivity; other ports require an explicit `http://` to choose HTTP.
- Use Python 3.13, FastAPI, SQLite, and a static browser frontend. Generate random case-sensitive codes; each successful creation gets a new code. Persist redirects and atomic usage counts; stats return `{"count": n}`. Malformed inputs/codes are 422; well-formed unknown codes are 404. Count redirect requests that reach the service and advise clients not to cache redirects.
- Caddy terminates public TLS on the frontend domain and its `api.` subdomain; restrict API browser CORS to the configured frontend origin. Swagger is opt-in and disabled by default.
- Frontend displays the generated URL and lets users copy manually if the browser refuses automatic clipboard access.
- Deployment regression report: preserve the browser receiver on native timer calls; check backend readiness without sending periodic HTTP requests or turning off real request logs.

## Tasks
- done 2518f0d — project/tooling scaffolding and executable quiet `check.sh`.
- done 9eb34e6 — URL validation and concurrent public-only protocol probing (review fixes verified).
- done 174a0c1 — SQLite persistence, API routes, response semantics, and docs toggle.
- done 273c5ad — browser UI and clipboard workflow (review fixes verified).
- done 2c22075 — isolated local HTTPS smoke verified, including cleanup and persistence after recreation.
- done 5b477e5 — GitHub CI verified locally with actionlint; no hosted run.
- done 96bb01f — shared parser output and assembly, unchanged tests passed.
- done `docs: record final specification audit` — independent review found no uncovered requirements. Final project gate, workflow lint, Compose validation and isolated local HTTPS smoke passed.
- done `fix: bind browser timers before form submission` — receiver-enforcing bootstrap regression fails without the fix and passes with it.
- todo Replace noisy HTTP readiness poll with TCP and verify through Compose.
- todo Audit deployment fixes against the spec and recheck verification.

## Follow-ups
- Dev HTTP client dependency emits a Starlette TestClient deprecation warning; gate passes, revisit on dependency maintenance.
- Clipboard behavior was verified with mocked APIs, not a real browser. No hosted CI run or public TLS deployment was attempted.
- Worker reported removing pre-existing local Docker image tags for `url-shortener`, `urlshortverify16685`, and `urlshort-smoke` backend/frontend builds during earlier smoke cleanup. The committed smoke script uses a unique throwaway project, and the final smoke left no resources for its project.
