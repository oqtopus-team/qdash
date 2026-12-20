# @oqtopus-team/qdash-mcp

A remote [Model Context Protocol](https://modelcontextprotocol.io/) server that gives MCP
clients such as Claude Code and Codex read-only access to QDash. It speaks Streamable HTTP
at `/mcp`, runs inside the QDash Agent Runtime, and is published through Caddy at
`<QDash URL>/mcp`.

The server keeps no tool code of its own. It offers the tools of
[`@oqtopus-team/pi-qdash`](../pi-qdash/), the same definitions and handlers that pi CLI and
the QDash web Agent run, and serves the pi-qdash skills as MCP resources.

## Connect a client

You need a QDash API token from **Settings → API Token**. Every request sends it as
`Authorization: Bearer <token>`; add `X-Project-Id: <project ID>` to read a project other
than your default one.

Claude Code:

```sh
claude mcp add --transport http qdash https://qdash.example.com/mcp \
  --header "Authorization: Bearer $QDASH_API_TOKEN" \
  --header "X-Project-Id: <project ID>"
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.qdash]
url = "https://qdash.example.com/mcp"
bearer_token_env_var = "QDASH_API_TOKEN"
http_headers = { "X-Project-Id" = "<project ID>" }
```

Any other client that supports Streamable HTTP and custom headers connects the same way.

## What it offers (Phase 1)

- **Tools**: the pi-qdash tools that
  [`tool-policy.ts`](../pi-qdash/extensions/lib/policy/tool-policy.ts) lists in
  `REMOTE_READ_TOOL_NAMES`: the audited read-only tools that code mode scripts may call, and
  the figure tools, which return figures as image content. Each is annotated
  `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`,
  `openWorldHint: false`, and returns pi-qdash's redacted text and image blocks.
- **Resources**: each skill under `packages/pi-qdash/skills/` as `qdash://skills/<skill>`
  (its `SKILL.md`), and its other Markdown documents as `qdash://skills/<skill>/<path>`.
  Read `qdash://skills/qdash` first.

## Security boundary

- **Read-only, fail-closed.** Only tools in `REMOTE_READ_TOOL_NAMES` are listed or run. A
  direct `tools/call` of any other name returns `isError: true` with a refusal, and nothing
  reaches QDash beyond the token check. That covers every reviewed write, every
  session-granted write, `qdash_create_pipeline_plan`, `qdash_raw_get`, `qdash_config_info`,
  the waiting tools, and any tool added to pi-qdash later until the policy lists it.
- **Caller identity only.** Each request acts as the token it carries. Before answering, the
  server checks the token with QDash (`GET /auth/me`) and, when the request names a project,
  the user's access to it with `GET /projects/{project_id}` (`/auth/me` ignores
  `X-Project-Id`). A missing or malformed bearer gets `401` with `WWW-Authenticate: Bearer`,
  a token QDash rejects `401 invalid_token`, a project the user may not read `403
  insufficient_scope`, and a project QDash does not have `404`. The server never reads
  `config.toml`, `config.ini`, `QDASH_TOKEN`, or any other `QDASH_*` variable for a request.
  Its QDash API URL and the web URL for links in tool results are handler options; the
  Agent Runtime sets them once at startup from its own `QDASH_BASE_URL` and `QDASH_WEB_URL`.
- **No connection arguments.** `profile`, `configPath`, and `useEnv` are removed from every
  offered schema and dropped from every call, so a caller cannot redirect the server to
  another QDash or make it read a local file.
- **Isolation.** Each request gets its own MCP server instance, and its tools run in a
  pi-qdash connection scope (`AsyncLocalStorage`): concurrent requests never share a token,
  project, or QDash context.
- **No secrets in output.** Tokens are never logged; logs name only the tool and outcome.
  Tool output keeps pi-qdash's redaction, and any text that quotes the caller's token,
  including a refusal that echoes a requested tool name, has it replaced.
- **Stateless transport.** The server issues no session ID. `POST /mcp` answers each request
  with JSON; `GET /mcp` and `DELETE /mcp` answer `405`, as the Streamable HTTP
  specification allows for a server without server-initiated streams or sessions. Requests
  with an `Origin` header are refused unless the origin is configured.

## Development

Install from the repository root, then:

```sh
task build-client-ts
bun run --filter '@oqtopus-team/qdash-mcp' check
bun run --filter '@oqtopus-team/qdash-mcp' test
```

`task ci-pi-packages` runs both. The tests start a fake QDash API and talk to the server
with the MCP SDK's own client; no QDash or hardware is needed.
