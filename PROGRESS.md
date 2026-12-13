# Progress

Baseline: 49739ebbb09533be8b8d2666799e7a3db04425988989b9f33f96c505b93c354f

## Decisions
- Interpret a URL without a protocol as a host with optional port/path/query/fragment, not a relative path. Accept explicit HTTP(S) without probing; reject malformed URLs and embedded credentials.
- Probe both schemes concurrently with bounded, read-only HTTP HEAD requests; a final HTTP response shows availability. Do not follow redirects, use proxies, or connect to non-public probe addresses; pin connections to vetted DNS results and verify TLS. Fall back to HTTPS if neither responds. Only probe ports 80/443 to limit outbound connectivity; other ports require an explicit `http://` to choose HTTP.
- Use Python 3.13, FastAPI, SQLite, and a static browser frontend. Generate random case-sensitive codes; each successful creation gets a new code. Persist redirects and atomic usage counts; stats return `{"count": n}`. Malformed inputs/codes are 422; well-formed unknown codes are 404. Count redirect requests that reach the service and advise clients not to cache redirects.
- Caddy terminates public TLS on the frontend domain and its `api.` subdomain; restrict API browser CORS to the configured frontend origin. Swagger is opt-in and disabled by default.
- Frontend displays the generated URL and lets users copy manually if the browser refuses automatic clipboard access.
- Deployment regression report: preserve the browser receiver on native timer calls; check backend readiness without sending periodic HTTP requests or turning off real request logs.
- User requested generated links without `api.` and confirmed keeping API-host redirects if removing them would break the API. Display and copy frontend-origin links; route exact eight-character GET paths on that host to the backend. Keep the full API host contract, including its documented `GET /{code}` route, unchanged.
- User requested a cleanup review and a deployment/API-focused README, and declined a separate contributor guide. Preserve behavior and interfaces; keep only the required short project map and minimal verification commands.
- “Potentially exist in the internet” means a multi-label DNS name under a delegated IANA root TLD or a public-unicast IP literal. Validate offline against a dated, vendored IANA list; don't require registration, DNS resolution, or reachability. Apply the same policy to explicit and schemeless inputs before any probe; keep existing stored links and protocol fallback unchanged.

## Tasks
- done 2518f0d — project/tooling scaffolding and executable quiet `check.sh`.
- done 9eb34e6 — URL validation and concurrent public-only protocol probing (review fixes verified).
- done 174a0c1 — SQLite persistence, API routes, response semantics, and docs toggle.
- done 273c5ad — browser UI and clipboard workflow (review fixes verified).
- done 2c22075 — isolated local HTTPS smoke verified, including cleanup and persistence after recreation.
- done 5b477e5 — GitHub CI verified locally with actionlint; no hosted run.
- done 96bb01f — shared parser output and assembly, unchanged tests passed.
- done f3f59e5 — independent review found no uncovered requirements. Final project gate, workflow lint, Compose validation and isolated local HTTPS smoke passed.
- done e9284be — receiver-enforcing browser bootstrap regression fails without the fix and passes with it.
- done 1541131 — bounded TCP probe and Compose smoke regression check.
- done 4361464 — independent spec audit found no new gaps. Gate, isolated local Compose smoke, and Chromium before/after verification passed.
- done 1912903 — UI displays/copies the public URL; Compose smoke verifies both redirect hosts and API-only stats/docs.
- done 3eae6a8 — independent public-link audit found no gaps; project gate and local HTTPS smoke passed.
- done cc20bec — README refocused, no contributor guide; cleanup survey identified no broad refactor.
- done 80463b2 — unused internal frontend fields and typedef removed; tests unchanged.
- done 53be448 — deployment/API docs and behavior-preserving cleanup verified; no discrepancies or remaining cleanup required.
- done 06af6a0 — gate and local HTTPS smoke passed; IANA snapshot ships with the backend.
- done `docs: record URL validation audit` — independent audit of the full spec found no gaps; final gate passed, no cleanup changes warranted.

## Follow-ups
- Dev HTTP client dependency emits a Starlette TestClient deprecation warning; gate passes, revisit on dependency maintenance.
- Real Chromium reproduced the pre-fix generic error with no POST and verified the fixed POST, link display, and clipboard write with a mocked API. The local HTTPS smoke test covered the real stack separately. No hosted CI run or public TLS deployment was attempted.
- Worker reported removing pre-existing local Docker image tags for `url-shortener`, `urlshortverify16685`, and `urlshort-smoke` backend/frontend builds during earlier smoke cleanup. The committed smoke script uses a unique throwaway project, and the final smoke left no resources for its project.
