# Caddy with per-client rate limiting (github.com/mholt/caddy-ratelimit), which core Caddy lacks.
# AWS WAF would do the same for about $6/month, a third of the demo's budget (ADR 0004).
FROM caddy:2.10.2-builder-alpine AS build
# Pinned to a commit: the plugin's only tag (v0.1.0) predates Caddy 2.10.
RUN xcaddy build --with github.com/mholt/caddy-ratelimit@5625512f24f6f59d6f64fb3aafe5eecff0b286db

FROM caddy:2.10.2-alpine
COPY --from=build /usr/bin/caddy /usr/bin/caddy
