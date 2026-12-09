# The browser entry point of QDash: Caddy serving the built UI and proxying /api and
# /prefect (config/caddy/). Build from the repository root:
#   docker build -f ui/Dockerfile .
# The settings the UI reads at startup (ENV, DEFAULT_THEME) are written to
# /srv/runtime-config.js when the container starts, so one image serves every deployment.
# Keep the Caddy image aligned with the caddy service in compose.dev-local.yaml.

FROM oven/bun:1.4.0 AS deps
WORKDIR /app
COPY ./ui/package.json ./ui/bun.lock ./
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile

FROM deps AS builder
COPY ./ui .
RUN bun run build

FROM caddy:2.10.2-alpine
COPY ./config/caddy/Caddyfile ./config/caddy/Caddyfile.common /etc/caddy/
COPY --chmod=755 ./config/caddy/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --from=builder /app/dist /srv
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
