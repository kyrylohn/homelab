# Caddy with a DNS-01 provider plugin, needed for the wildcard certificate.
# Swap the plugin for your DNS provider (https://github.com/caddy-dns).
FROM caddy:2-builder AS builder
RUN xcaddy build --with github.com/caddy-dns/cloudflare

FROM caddy:2
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
