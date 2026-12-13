# URL shortener

A URL shortening web service: a static browser UI plus a Python API, deployed
with Docker Compose behind Caddy. See `SPEC.md` for the requirements.

## Deployment (Docker Compose)

Prerequisites:

- Docker with Compose v2 on the deployment host.
- DNS records (A/AAAA) for your main hostname (`$DOMAIN`) and the API
  subdomain `api.$DOMAIN`, both pointed at that host. Caddy obtains
  certificates automatically (Let's Encrypt for public domains; its internal
  CA for local `*.localhost` names).
- Inbound traffic to the proxy on TCP 80 and 443, and optionally UDP 443
  (HTTP/3). Only the proxy publishes ports; Caddy redirects HTTP to HTTPS.

1. Copy `.env.example` to `.env` and set `DOMAIN` to the bare, lower-case
   hostname (no scheme, path, or port). Compose refuses to start without it.
   Optionally set `ENABLE_DOCS=true` to expose Swagger at
   `https://api.$DOMAIN/docs` (off by default).
2. Start the stack:

   ```sh
   docker compose up -d --build
   ```

The proxy starts once the frontend and backend are healthy. Short links live
in a SQLite database in the `backend-data` named volume; Caddy's certificates
and configuration live in `caddy-data` and `caddy-config`. `docker compose
down` keeps all of them — add `-v` only when you mean to destroy the data.

### Upgrading an existing deployment

After pulling changes, rebuild and recreate the containers:

```sh
docker compose up -d --build --force-recreate
```

Caddy can reload configuration dynamically, but recreating the proxy after
`Caddyfile` changes is the reliable way to pick them up. Named volumes are
preserved, so existing short links survive.

### Link formats

A generated link looks like `https://$DOMAIN/{code}` (8 ASCII letters/digits).
On the main domain Caddy routes only `GET` requests whose path is exactly an
8-character code to the backend (direct 308, no intermediate redirect); every
other request stays with the frontend. The API host keeps serving the same
redirect for backwards compatibility, so links of the form
`https://api.$DOMAIN/{code}` keep working too.

## API

Base URL: `https://api.$DOMAIN` (in the Compose deployment).

| Endpoint | Success | Common errors |
| --- | --- | --- |
| `POST /` | `201` `{"code": "AbCd1234"}` | `415` wrong media type, `422` invalid URL or body |
| `GET /{code}` | `308` to the original URL, `Cache-Control: no-store`; every hit counts | `422` malformed code, `404` unknown code |
| `GET /{code}/stats` | `200` `{"count": n}`, `Cache-Control: no-store`; reading stats never counts a hit | `422` malformed code, `404` unknown code |

Example:

```sh
curl -s https://api.example.com/ \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.org/page"}'
# {"code":"AbCd1234"}
```

Notes:

- Input URLs are at most 8192 characters. `http`/`https` URLs are validated
  and normalized without any network probing; schemeless `host[:port]...`
  references are probed for reachability — on ports 80/443 both schemes are
  tried concurrently with HTTPS preferred, and if neither answers the HTTPS
  form is used. Any other explicit port is not probed and is assumed HTTPS.
  Probing only ever contacts public unicast addresses. Validation errors
  never echo the submitted input.
- Hosts must have internet potential, checked syntactically before any
  probing (DNS resolution is never consulted): a DNS name needs at least two
  labels and a final label that is a delegated IANA root-zone TLD, and IP
  literals must be public unicast addresses. So `qwe` and `qwe.qwe` are
  rejected, while e.g. `example.com` and `8.8.8.8` pass.
- The TLD list is a vendored snapshot of
  `https://data.iana.org/TLD/tlds-alpha-by-domain.txt`
  (`backend/src/shortener/data/tlds-alpha-by-domain.txt`, version 2026121201,
  SHA256 `703bf2d40909ab9679541b7ca91af85aed3ccdc552404be1fdf983c3aafce6e0`).
  Refresh it by replacing that file with the current dated plaintext list.
- Requests that need the database return `503` if storage is unavailable.
  The API proxy returns `413` for request bodies above 128 KB.
- With `ENABLE_DOCS=true`, Swagger is served at `/docs` and the OpenAPI schema
  at `/openapi.json` on the API host; ReDoc is never served.

## Layout

- `compose.yaml`, `Caddyfile`, `.env.example` — the three-service deployment
  (proxy/frontend/backend) and its routing.
- `backend/` — FastAPI API: `src/shortener/` (`app.py` routes, `urls.py`
  validation/normalization, `probe.py` reachability probe, `store.py` SQLite
  persistence, `data/tlds-alpha-by-domain.txt` vendored IANA snapshot),
  pytest suite, `Dockerfile`.
- `frontend/` — static UI (`index.html`, `app.js`, `styles.css`, no build
  step), offline `node:test` suite, `Dockerfile`.
- `check.sh` — the single gate: formatting, lint, types, tests.
- `smoke.sh` — offline HTTPS smoke test of the whole Docker deployment.
- `.github/workflows/ci.yml` — CI: the gate, Compose validation, smoke test.
