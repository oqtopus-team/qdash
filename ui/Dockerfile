# The API URL is inlined into the browser bundle at build time. The environment
# badge (ENV) and default theme (DEFAULT_THEME) are read per request at runtime,
# so one image serves every deployment.
ARG NEXT_PUBLIC_API_URL=/api

FROM oven/bun:1.4.0 AS base
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1

FROM base AS deps
COPY ./ui/package.json ./package.json
COPY ./ui/bun.lock ./bun.lock
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile

FROM deps AS builder
ARG NEXT_PUBLIC_API_URL
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL
COPY ./ui .
# UI contract tests reference this fixture relative to the UI root at /app.
COPY ./agent-runtime/testdata/presentation-v1.json /agent-runtime/testdata/presentation-v1.json
# Use Turbopack for faster builds with build cache
RUN --mount=type=cache,target=/app/.next/cache \
    bun run next build --turbo

# Standalone output - no need for bun install in runner
FROM node:26.13.1-alpine AS runner
ARG NEXT_PUBLIC_API_URL
WORKDIR /app
ENV NODE_ENV=production \
    HOST=0.0.0.0 \
    NEXT_TELEMETRY_DISABLED=1
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL
# ENV and DEFAULT_THEME come from the container environment at runtime;
# src/lib/runtimeConfig.ts defaults them when unset.

# Copy standalone output (includes minimal node_modules)
COPY --from=builder /app/.next/standalone ./
# Copy static files
COPY --from=builder /app/.next/static ./.next/static
COPY --from=builder /app/public ./public

# Next.js standalone uses PORT and HOSTNAME env vars
ENV PORT=5714
ENV HOSTNAME=0.0.0.0

CMD ["node", "server.js"]
