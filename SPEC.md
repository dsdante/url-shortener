# URL shortener

Build a simple URL shortening web service.

A short code is an 8-character long string containing English letters (upper and lower case) and digits.

Make the UI simple and modern-looking. When a short link is generated, copy it automatically to the clipboard.

It should be deployed with Docker Compose in three services: proxy, frontend, backend.
Use Caddy as the reverse proxy, define the domain name in `.env`. The frontend should be available
at `https://domain-name` (set in `.env`); the backend should be available at `https://api.domain-name`.
Add an option to expose the backend's Swagger or Scalar page at `/docs`.

Write the backend on Python. Implement the following methods:
- `POST /` accepting `{"url": "..."}` - validates the URL format and returns `{"code": "..."}`.
- `GET /{code}` - HTTP 308 Permanent Redirect to the original URL.
- `GET /{code}/stats` - usage count.
Implement the appropriate HTTP return codes for all validation failures and other errors.

Validation should only pass URLs that can potentially exist in the internet (`qwe` and `qwe.qwe` should not pass).

If the user entered a valid path without a protocol (`https://` or `http://`), try accessing both. Add `https://` if
it's available or if neither is. Check them at the same time for less lag.

Add GitHub CI checks.
