FROM oven/bun:1.4.0

WORKDIR /app

# Isolate pi's config/package directory from any global ~/.pi/agent.
ENV PI_CODING_AGENT_DIR=/app/.pi-agent
ENV AGENT_WORK_DIR=/app/workspace
ENV AGENT_STATE_DIR=/app/state
# The runtime writes it on first start when it is missing (ensureRuntimeTokenFile);
# compose.yaml shares its volume read-only with the API.
ENV AGENT_RUNTIME_TOKEN_FILE=/run/agent-runtime-auth/token
# The Agent workspace (agent-exec). Set it empty in .env to offer no workspace.
ENV AGENT_EXEC_SOCKET=/run/agent-exec/exec.sock

# The runtime, pi packages, TypeScript client, and TypeScript SDK share the repository lockfile.
COPY package.json bun.lock ./
COPY agent-runtime/package.json ./agent-runtime/package.json
COPY packages/pi-qdash ./packages/pi-qdash
COPY packages/pi-qcaleval ./packages/pi-qcaleval
COPY clients/typescript ./clients/typescript
COPY sdks/typescript ./sdks/typescript
# The client bundles declarations from the shared generated API schemas.
COPY ui/src/schemas ./ui/src/schemas
RUN bun install --frozen-lockfile
RUN bun run build:client && bun run build:sdk

WORKDIR /app/agent-runtime
COPY agent-runtime/src ./src
# exec/protocol.ts is shared with the Agent workspace's server (exec/Dockerfile).
COPY agent-runtime/exec ./exec
# The render_ui catalog and validation, shared with the chat UI (src/tools/ui-tool.ts).
# Its imports resolve from /app/node_modules, installed from the root manifest.
COPY ui/src/lib/agentUiSpec.ts /app/ui/src/lib/agentUiSpec.ts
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

CMD ["bun", "src/server.ts"]
