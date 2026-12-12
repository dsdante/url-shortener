# Static frontend served by Caddy's file server on :8080.
FROM caddy:2.10.2-alpine

COPY Caddyfile /etc/caddy/Caddyfile
COPY index.html app.js styles.css /srv/

EXPOSE 8080

# Readiness: the file server answers GET / with the index page.
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=5 \
    CMD wget -q --spider http://127.0.0.1:8080/ || exit 1
