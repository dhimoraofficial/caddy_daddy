# Stage 1: Build custom Caddy binary with plugins using official Caddy builder
FROM caddy:2.11.9-builder-alpine AS builder

RUN xcaddy build \
    --with github.com/caddyserver/cache-handler@v0.17.0 \
    --with github.com/darkweak/storages/badger/caddy@v0.0.23 \
    --with github.com/darkweak/storages/redis/caddy@v0.0.23 \
    --with github.com/pberkel/caddy-storage-redis@v1.9.0 \
    --with github.com/mholt/caddy-ratelimit@v0.1.0

# Stage 2: Minimal runtime image
FROM caddy:2.11.9-alpine

COPY --from=builder /usr/bin/caddy /usr/bin/caddy

COPY Caddyfile /etc/caddy/Caddyfile

EXPOSE 80 443
