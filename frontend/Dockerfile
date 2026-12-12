# Static frontend served by Caddy; TLS is terminated at the proxy service.
FROM caddy:2.10.2-alpine

COPY Caddyfile /etc/caddy/Caddyfile
COPY index.html styles.css app.js shorten.js /srv/