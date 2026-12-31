FROM oven/bun:1.4.0

WORKDIR /app

# Isolate pi's config/package directory from any global ~/.pi/agent.
ENV PI_CODING_AGENT_DIR=/app/.pi-agent
ENV AGENT_WORK_DIR=/app/workspace
ENV AGENT_STATE_DIR=/app/state
# The runtime writes it on first start when it is missing (ensureRuntimeTokenFile);
# compose.yaml shares its volume read-only with the API.
ENV AGENT_RUNTIME_TOKEN_FILE=/run/agent-runtime-auth/token
# The Agent workspace (agent-sandbox). Set it empty in .env to offer no workspace.
ENV AGENT_SANDBOX_SOCKET=/run/agent-sandbox/sandbox.sock

# The runtime, pi packages, remote MCP server, agent UI spec, TypeScript client, and
# TypeScript SDK share the repository lockfile.
COPY package.json bun.lock ./
COPY agent-runtime/package.json ./agent-runtime/package.json
COPY packages/pi-qdash ./packages/pi-qdash
COPY packages/pi-qcaleval ./packages/pi-qcaleval
# The remote MCP server mounted at /mcp; it runs pi-qdash's read-only tools as the caller.
COPY packages/qdash-mcp ./packages/qdash-mcp
# The render_ui catalog and validation, shared with the chat UI (src/tools/ui-tool.ts).
COPY packages/agent-ui-spec ./packages/agent-ui-spec
COPY clients/typescript ./clients/typescript
COPY sdks/typescript ./sdks/typescript
RUN bun install --frozen-lockfile
RUN bun run build:client && bun run build:sdk

WORKDIR /app/agent-runtime
COPY agent-runtime/src ./src
# sandbox/protocol.ts is shared with the Agent workspace's server (sandbox/Dockerfile).
COPY agent-runtime/sandbox ./sandbox
# Default agent language, model, and classifier settings (CONFIG_ROOT in src/runtime.ts).
# The runtime reads nothing else under /app/config; compose.yaml mounts ./config over it.
COPY config/agent /app/config/agent
# The agent dir and workspace are written at runtime (models.json, agent files),
# so hand /app to the unprivileged user the base image ships before dropping root.
# The credential directory is bun-owned so a new named volume mounted there
# inherits that owner and the runtime can create the token in it.
RUN mkdir -p $PI_CODING_AGENT_DIR $AGENT_WORK_DIR $AGENT_STATE_DIR /run/agent-runtime-auth \
    && chown -R bun:bun /app /run/agent-runtime-auth
USER bun

# Stamp the MCP code copied into this image, even if the checkout moves before restart.
ARG QDASH_BUILD_REVISION=""
ENV QDASH_BUILD_REVISION=$QDASH_BUILD_REVISION

CMD ["bun", "src/server.ts"]
