# The browser entry point of QDash: Caddy serving the built UI and proxying /api and
# /prefect (config/caddy/). Build from the repository root:
#   docker build -f ui/Dockerfile .
# The settings the UI reads at startup (ENV, DEFAULT_THEME) are written to
# /srv/runtime-config.js when the container starts, so one image serves every deployment.
# Keep the Caddy image aligned with the caddy service in compose.dev-local.yaml.

# The UI is a member of the root Bun workspace and installs from the root bun.lock. Only the
# root manifest, the lockfile, and the UI manifest enter the install layer, and only ui/ enters
# the build layer, so changes in other workspace packages keep both layers cached. A frozen
# install skips workspace members whose manifests are absent.
FROM oven/bun:1.4.0 AS deps
WORKDIR /app
COPY ./package.json ./bun.lock ./
COPY ./ui/package.json ./ui/package.json
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile --filter ui

FROM deps AS builder
COPY ./ui ./ui
WORKDIR /app/ui
RUN bun run build

FROM caddy:2.10.2-alpine
COPY ./config/caddy/Caddyfile ./config/caddy/Caddyfile.common /etc/caddy/
COPY --chmod=755 ./config/caddy/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --from=builder /app/ui/dist /srv
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
