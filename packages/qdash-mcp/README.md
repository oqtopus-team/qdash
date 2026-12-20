# @oqtopus-team/qdash-mcp

A [Model Context Protocol](https://modelcontextprotocol.io/) server that gives MCP clients
such as Claude Code and Codex access to QDash: its reads, and its writes, each reviewed write
approved by the user in the MCP client (see [Writes and approval](#writes-and-approval)). It
runs in two modes:

- **Remote** (Streamable HTTP at `/mcp`): runs inside the QDash Agent Runtime and is
  published through Caddy at `<QDash URL>/mcp`. Each request carries the user's QDash token.
- **Local** (stdio, the `qdash-mcp` command): runs on your machine with your QDash client
  configuration, the same `~/.config/qdash/config.toml` profiles pi CLI and the SDKs use.

The server keeps no tool code of its own. It offers the tools of
[`@oqtopus-team/pi-qdash`](../pi-qdash/), the same definitions and handlers that pi CLI and
the QDash web Agent run, and serves the pi-qdash skills as MCP resources.

## Connect a client to the remote endpoint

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

### Behind Cloudflare Access

Cloudflare Access signs browsers in interactively: an unauthenticated request is answered
with a `302` redirect to the Access login page. MCP clients do not follow that flow. On a
redirect or a non-MCP answer they start MCP's own OAuth discovery
(`/.well-known/oauth-protected-resource`), which Access does not serve, so the connection
fails. A deployment behind Access has two options:

- **Service token** (recommended): create a Cloudflare Access service token, allow it in a
  Service Auth policy of the QDash application, and send it with every request in
  `CF-Access-Client-Id` and `CF-Access-Client-Secret`, next to the QDash bearer token.
  Access checks the service token; QDash still checks the user's token.
- **Bypass Access on `/mcp`**: add a Bypass policy for the `/mcp` path and rely on QDash's
  own authentication, which every request already passes (see
  [Security boundary](#security-boundary)).

Claude Code with a service token, in the project's `.mcp.json`. Claude Code expands
`${VAR}` (and `${VAR:-default}`) in `headers` each time it starts the server, so the file holds
only the variable names:

```json
{
  "mcpServers": {
    "qdash": {
      "type": "http",
      "url": "https://qdash.example.com/mcp",
      "headers": {
        "Authorization": "Bearer ${QDASH_API_TOKEN}",
        "CF-Access-Client-Id": "${CF_ACCESS_CLIENT_ID}",
        "CF-Access-Client-Secret": "${CF_ACCESS_CLIENT_SECRET}"
      }
    }
  }
}
```

`claude mcp add --header` does not keep variables: in
`--header "Authorization: Bearer $QDASH_API_TOKEN"` your shell replaces `$QDASH_API_TOKEN`
before Claude Code runs, and Claude Code stores the resulting secret in its configuration.
Use the command only for a token you are willing to keep in that file, or write the
`.mcp.json` entry above instead.

Codex, reading all three values from the environment:

```toml
[mcp_servers.qdash]
url = "https://qdash.example.com/mcp"
bearer_token_env_var = "QDASH_API_TOKEN"
env_http_headers = { "CF-Access-Client-Id" = "CF_ACCESS_CLIENT_ID", "CF-Access-Client-Secret" = "CF_ACCESS_CLIENT_SECRET" }
```

Codex reads the variables when it connects, so its configuration holds names only.

## Run it locally over stdio

The `qdash-mcp` command serves the same tools and skills over stdio, connected with a profile
of your QDash client configuration instead of a per-request token. It needs Bun and a checkout
of this repository with dependencies installed (`bun install` at the repository root).

```text
qdash-mcp [--profile <name>] [--config <path>] [--use-env] [--read-only]
```

- No option: the `QDASH_*` environment when `QDASH_BASE_URL` is set, else
  `~/.config/qdash/config.toml` (or `$XDG_CONFIG_HOME/qdash/config.toml`) with its
  `default_profile`, else the legacy `config.ini` next to it.
- `--profile <name>`: that profile of the config file.
- `--config <path>`: another config file, `.toml` or legacy INI.
- `--use-env`: the `QDASH_*` variables (`QDASH_BASE_URL`, `QDASH_API_TOKEN`,
  `QDASH_CF_ACCESS_CLIENT_ID`, `QDASH_CF_ACCESS_CLIENT_SECRET`, ...).
- `--read-only`: offer the read-only tools only (see
  [Writes and approval](#writes-and-approval)).

The profile is fixed when the server starts. Tool calls cannot switch it: `profile`,
`configPath`, and `useEnv` are removed from the tools as on the remote endpoint. A profile's
`cf_access_client_id` and `cf_access_client_secret` are sent on every request, so a QDash
behind Cloudflare Access works with the service token already in `config.toml`:

```toml
default_profile = "lab"

[lab]
base_url = "https://qdash.example.com/api"
api_token_env = "QDASH_LAB_TOKEN"
cf_access_client_id = "<client ID>.access"
cf_access_client_secret = "<client secret>"
```

Claude Code:

```sh
claude mcp add qdash -- bun /path/to/qdash/packages/qdash-mcp/src/cli.ts --profile lab
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.qdash]
command = "bun"
args = ["/path/to/qdash/packages/qdash-mcp/src/cli.ts", "--profile", "lab"]
```

Standard output carries only MCP messages. Usage, errors, a one-line log per tool call, and
anything printed with `console` go to standard error. There, and in tool results and refusals,
these values are replaced by `[redacted]`: the profile's token, Cloudflare Access secret, and
password; the bearer token a username/password sign-in obtains; and the values of
`QDASH_TOKEN`, `QDASH_API_TOKEN`, `QDASH_PASSWORD`, `QDASH_CF_ACCESS_CLIENT_SECRET`, and the
variable `QDASH_PASSWORD_ENV` names.

## What it offers

- **Tools**: the pi-qdash tools that
  [`tool-policy.ts`](../pi-qdash/extensions/lib/policy/tool-policy.ts) lists in
  `REMOTE_READ_TOOL_NAMES`: the audited read-only tools that code mode scripts may call, and
  the figure tools, which return figures as image content. Each is annotated
  `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`,
  `openWorldHint: false`, and returns pi-qdash's redacted text and image blocks. A tool's
  description ends with a `Guidance:` list of its pi-qdash `promptGuidelines`, leaving out
  any guideline that names a tool this server does not offer or a pi CLI feature.
- **Resources**: each skill under `packages/pi-qdash/skills/` as `qdash://skills/<skill>`
  (its `SKILL.md`), and its other Markdown documents as `qdash://skills/<skill>/<path>`, each
  described by its first heading and sentence. Read `qdash://skills/qdash` first.
  `qdash://guide/tool-routing` names the tools to start with per request type (stored values,
  diagnosis, measurement preparation), from pi-qdash's `tool-intents.ts`; the `initialize`
  instructions include the same guide.
- **Prompts**: read-only starting points a client can offer as commands. Each names only
  offered tools and `qdash://` resources; every argument is optional except `target`.

  | Prompt | Arguments | Does |
  | --- | --- | --- |
  | `chip-health` | `chipId` | Current state, degraded targets, and next checks of a chip |
  | `triage-execution` | `executionId`, `chipId` | Diagnose an execution's failed or warned tasks |
  | `investigate-target` | `target`, `chipId` | Recent behavior and drift of a qubit or coupling |
  | `calibration-guide` | `chipId`, `target`, `goal` | Plan calibration steps without running them |

## Writes and approval

Both modes offer writes without any setting: a reviewed write runs only after its user approves
that exact call in the MCP client, and a client that cannot ask its user cannot run one. pi-qdash's
[`tool-policy.ts`](../pi-qdash/extensions/lib/policy/tool-policy.ts) (`remoteToolKind`)
decides what is offered, with these MCP annotations:

| Kind | Tools | `readOnlyHint` | `destructiveHint` | `idempotentHint` |
| --- | --- | --- | --- | --- |
| Read | `REMOTE_READ_TOOL_NAMES` | true | false | true |
| Wait | `REMOTE_WAIT_TOOL_NAMES` (`qdash_wait_execution`, ...) | true | false | true |
| Proposal | `qdash_create_pipeline_plan` | false | false | false |
| Session-granted write | `SESSION_GRANTED_WRITE_TOOL_NAMES` | false | false | false |
| Reviewed write | `REVIEWED_WRITE_TOOL_NAMES` | false | true | false |

Every tool has `openWorldHint: false`. `qdash_raw_get`, `qdash_config_info`,
`qdash_create_forum_image_reply` (it uploads files from the server's own disk), and every
unlisted tool stay refused.

To restrict a server to the read-only tools, start the stdio server with `--read-only`, or set
`QDASH_MCP_READ_ONLY=1` (or `true`, any case) in the environment of the stdio server or the
Agent Runtime. Read-only, the remote endpoint is stateless (see
[Security boundary](#security-boundary)).

- **Reviewed writes ask the user through MCP elicitation.** Before a reviewed write runs, the
  server snapshots its validated arguments (`canonicalArgs`), refuses a call QDash would refuse
  (`preApprovalProblems`), fetches the stored plan a `qdash_run_pipeline` call names as the
  caller, and sends the client a form with pi-qdash's review text (`gateDialogMessage`) and one
  `approve` checkbox, unchecked by default. The write runs once, with exactly the approved
  arguments and plan, only when the user accepts with `approve: true`. A decline, a cancel,
  an unchecked box, a timeout (10 minutes), or a cancelled call sends no write to QDash; the
  token check and the plan read for the review may already have reached it.
- **No elicitation, no reviewed writes.** A client that does not declare form elicitation
  gets `isError: true` for every reviewed write. The server refuses before it reads a plan, so
  only the request's token check reaches QDash, and no write is sent. No argument, such as
  `confirmWrite`, approves a write.
- **Session-granted writes** (`qdash_run_agent_session_step`, `qdash_record_agent_decision`,
  ...) run without a per-call form: they act only inside an agent session the user approved
  once with a reviewed `qdash_create_agent_session`, and QDash checks each call.
- **Progress.** A call whose request carries `_meta.progressToken` gets
  `notifications/progress`: a tool's partial results, and for a wait, a note every 15 s that
  it still waits. Cancelling the request aborts the wait.
- **Sessions on the remote endpoint.** Elicitation and progress need a stream to the client,
  so `/mcp` keeps Streamable HTTP sessions (`Mcp-Session-Id`): `POST` creates one with
  `initialize`, `GET` opens its stream, and `DELETE` ends it. A session belongs to the token
  and `X-Project-Id` that created it. Ownership is checked against a SHA-256 digest of the
  token, compared in constant time; any other token or project gets `404`, as if the session
  did not exist. The session's tools still need the token itself to call QDash as that user,
  so it stays in the session's memory (never logged or stored) until the session closes. At
  most 64 sessions are open; one idle for 30 minutes is closed, and a shutdown closes them all.
  Every request of a session is checked with QDash again, like a stateless request.
  While the Agent Runtime drains for a shutdown, `/mcp` starts no new work and answers `503`,
  except that a session's owner can still send JSON-RPC responses (an approval answer) and
  `notifications/cancelled` for calls already running, and `DELETE` the session.

Approval messages, progress messages, and errors are scrubbed like tool results.

## Security boundary

These rules describe the remote endpoint; [Writes and approval](#writes-and-approval) adds
what applies to writes and sessions. The local stdio server keeps the same fail-closed tool
set, schemas, and output scrubbing, but connects as the profile it was started with.

- **Fail-closed.** Only the tools the policy lists are listed or run: with writes (the
  default) the kinds in the table above, read-only (`QDASH_MCP_READ_ONLY=1`) the tools in
  `REMOTE_READ_TOOL_NAMES`. A direct `tools/call` of any other name returns `isError: true`
  with a refusal, and nothing reaches QDash beyond the token check. That always covers
  `qdash_raw_get`, `qdash_config_info`, `qdash_create_forum_image_reply`, and any tool added to
  pi-qdash later until the policy lists it.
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
- **Isolation.** Each session (each request, read-only) gets its own MCP server instance, and
  its tools run in a pi-qdash connection scope (`AsyncLocalStorage`): concurrent sessions and
  requests never share a token, project, or QDash context.
- **No secrets in output.** Tokens are never logged; logs name only the tool and outcome.
  Tool output keeps pi-qdash's redaction, and any text that quotes the caller's token,
  including a refusal that echoes a requested tool name, has it replaced.
- **Stateless transport when read-only.** The server issues no session ID. `POST /mcp`
  answers each request with JSON; `GET /mcp` and `DELETE /mcp` answer `405`, as the Streamable HTTP
  specification allows for a server without server-initiated streams or sessions.
- **Origins.** In either mode, requests with an `Origin` header are refused unless the origin
  is configured.

## Development

Install from the repository root, then:

```sh
task build-client-ts
bun run --filter '@oqtopus-team/qdash-mcp' check
bun run --filter '@oqtopus-team/qdash-mcp' test
```

`task ci-pi-packages` runs both. The tests start a fake QDash API and talk to the server
with the MCP SDK's own client, over HTTP, over stdio against a temporary `config.toml`, and
in memory; no QDash or hardware is needed.
