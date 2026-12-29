# @oqtopus-team/qdash-mcp

A [Model Context Protocol](https://modelcontextprotocol.io/) server that gives MCP clients
such as Claude Code, Codex (CLI and App), OpenCode, and Antigravity access to QDash: its reads,
and its writes, each reviewed write
approved by the user in the MCP client (see [Writes and approval](#writes-and-approval)). For the
Pi CLI, use the native [`@oqtopus-team/pi-qdash`](../pi-qdash/) extension instead of MCP. It
runs in two modes:

- **Remote** (Streamable HTTP at `/mcp`, recommended): runs inside the QDash Agent Runtime, or as
  `qdash-mcp serve` beside `qdash server start` (see
  [Run the remote endpoint on its own](#run-the-remote-endpoint-on-its-own)), and is
  published through Caddy at `<QDash URL>/mcp`. Each request carries the user's QDash token.
- **Local** (stdio, the `qdash-mcp` command): fallback for desktop clients (such as Claude
  Desktop) that cannot read HTTP headers from environment variables; runs on your machine with your
  QDash client configuration, the same `~/.config/qdash/config.toml` profiles pi CLI and the SDKs
  use.

For browser login in Codex, see [Cloudflare Managed OAuth](../../deploy/README.md#optional-remote-mcp-with-cloudflare-managed-oauth).
The Agent Runtime serves `/mcp/<project-id>` on the existing web host with the same
[writes and approval](#writes-and-approval) rules as `/mcp`. OAuth sessions belong to the
verified QDash account and URL project. Each request supplies its current signed assertion.
Both endpoints follow `QDASH_MCP_TELEMETRY` for [usage counts](#usage-counts).
OAuth calls count toward the project in the URL.
The private QDash API verifies the signed Access assertion and checks project membership.
The exact `/mcp` path keeps its regular QDash bearer authentication. Standalone `serve` and
local stdio do not use this OAuth integration.

The server keeps no tool code of its own. It offers the tools of
[`@oqtopus-team/pi-qdash`](../pi-qdash/), the same definitions and handlers that pi CLI and
the QDash web Agent run, and serves the pi-qdash skills as MCP resources.

## Execution webhooks

Enable this optional feature on a single Agent Runtime to deliver execution events to
clients that support [MCP Events](https://modelcontextprotocol.io/seps/3415-events-extension) over webhooks. Use the direct
`/mcp` or Managed OAuth `/mcp/<project-id>` endpoint. Standalone
`serve`, and stdio do not deliver these webhooks.

1. Build the API, user-flow worker and Agent Runtime from the same revision. Use a private,
   local, shared directory for the inbox. In Linux Compose, set its group to the runtime's
   `bun` GID and mode to `2770` so files inherit that group. The API and worker must be able
   to create files there and the runtime must be able to read and remove them.
2. Generate a fresh 32-byte binary key once, for example with
   `(umask 077 && openssl rand -out /secure/qdash-events.key 32)` at an unused path.
   Give the runtime user read access. Keep the key separate from the inbox and the state
   volume. Only the runtime needs the key. Preserve it across restarts.
3. Set `QDASH_EVENT_DIR` and `QDASH_EVENT_KEY` to the absolute host paths of that directory
   and key file. The client supplies its HTTPS callback URL when subscribing. Allow outbound
   HTTPS to the receiver's public IPv4 addresses on port 443. Redirects are refused.
   Optionally restrict callbacks to one exact hostname with `QDASH_EVENT_HOST` (lowercase,
   without scheme, port or path). The runtime verifies the receiver by signed challenge.
4. Add `-f packages/qdash-mcp/compose.events.yaml` after your existing Compose files and use
   `--profile agent`. For a source checkout, validate the configuration before starting it
   with `docker compose --profile agent -f compose.yaml -f deploy/compose.build.yaml -f packages/qdash-mcp/compose.events.yaml config -q`.
5. Refresh the event catalog in the client and check that `events/list` shows `execution.started`,
   `execution.completed`, `execution.failed` and `execution.cancelled`. Subscribe to events for
   one test chip. Verify that a normal test execution triggers a start and exactly one
   terminal event type. Stop monitoring and verify that the next execution stays silent.

The runtime handles `events/subscribe` and `events/unsubscribe` on the authenticated MCP
endpoint. Optional exact filters are `chip_id` and `flow_name`. Events identify the project,
execution, chip and flow. One calibration run can contain several executions. Match updates
by project and execution ID, and deduplicate by event ID. Delivery order can vary.

The runtime checks the shared inbox every second. It encrypts subscription credentials
(including the bearer token or Access assertion), signing secrets and pending deliveries
in `mcp-events.enc` under `AGENT_STATE_DIR`. Keep this volume private. Subscriptions
last at most 24 hours and expire no later than the verified Access assertion. A refresh
must supply current credentials. The runtime rechecks account and project access before
delivery. Limits are 64 subscriptions per account and 512 per runtime.

Delivery is best effort. The worker can finish even if the inbox is unavailable. Monitor
inbox space and logs. Transient delivery failures receive up to five retries. A 410 ends
the subscription. There is no cursor replay. To disable, stop monitoring first, then
recreate all three services without the overlay.

## Ask your agent to set it up

Paste one of these prompts into Claude Code, Codex (CLI or App), OpenCode, or Antigravity, with
the placeholders filled in, and the agent configures QDash MCP for itself. You can also copy a
pre-filled prompt from **Settings → Agent Integration** in QDash. Both keep secrets out of the
client's configuration and check the connection with a read only.

Remote endpoint (Streamable HTTP, recommended):

```text
Add the QDash MCP server to this agent's MCP configuration as "qdash": the project's
.mcp.json for Claude Code, ~/.codex/config.toml for Codex, opencode.json for OpenCode, or
~/.gemini/config/mcp_config.json for Antigravity. Use the Streamable HTTP endpoint
<QDash URL>/mcp, sending "Authorization: Bearer <token>" from the QDASH_API_TOKEN
environment variable and "X-Project-Id: <project ID>". Follow
packages/qdash-mcp/README.md in the QDash repository. Never write a token, password, or
Cloudflare Access secret into a configuration file: refer to environment variables, and if
this client cannot read a header from the environment, set up the local stdio server with a
~/.config/qdash/config.toml profile instead. Then read qdash://skills/qdash and verify
upstream access with one read-only call, qdash_list_chips, and make no writes.
```

Local stdio:

```text
Add the QDash MCP server to this agent's MCP configuration as "qdash": the project's
.mcp.json for Claude Code, ~/.codex/config.toml for Codex, opencode.json for OpenCode, or
~/.gemini/config/mcp_config.json for Antigravity. Run it over stdio as
`bun <QDash checkout>/packages/qdash-mcp/src/cli.ts --profile <profile>` (or `--use-env`
behind Cloudflare Access), following packages/qdash-mcp/README.md; run `bun install` and
`bun run build:sdk` at the checkout's root first if needed. The profile lives in
~/.config/qdash/config.toml; if it is missing, ask me for its values. Never write a token,
password, or Cloudflare Access secret into the MCP configuration or config.toml: use the
profile's api_token_env (or `--use-env`) to refer to environment variables. Then read
qdash://skills/qdash and verify upstream access with one read-only call, qdash_list_chips,
and make no writes.
```

## Connect a client to the remote endpoint

You need a QDash API token from **Settings → API Token**. Every request sends it as
`Authorization: Bearer <token>`; add `X-Project-Id: <project ID>` to read a project other
than your default one.

Codex CLI and App (`~/.codex/config.toml`):

```toml
[mcp_servers.qdash]
url = "https://qdash.example.com/mcp"
bearer_token_env_var = "QDASH_API_TOKEN"
http_headers = { "X-Project-Id" = "<project ID>" }
```

Claude Code (`.mcp.json`, keeping the token in `QDASH_API_TOKEN`):

```json
{
  "mcpServers": {
    "qdash": {
      "type": "http",
      "url": "https://qdash.example.com/mcp",
      "headers": {
        "Authorization": "Bearer ${QDASH_API_TOKEN}",
        "X-Project-Id": "<project ID>"
      }
    }
  }
}
```

OpenCode (`opencode.json`; V2 uses `mcp.servers`, while V1 places `qdash` directly under `mcp`):

```json
{
  "mcp": {
    "servers": {
      "qdash": {
        "type": "remote",
        "url": "https://qdash.example.com/mcp",
        "oauth": false,
        "headers": {
          "Authorization": "Bearer {env:QDASH_API_TOKEN}",
          "X-Project-Id": "<project ID>"
        }
      }
    }
  }
}
```

Antigravity (`~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "qdash": {
      "serverUrl": "https://qdash.example.com/mcp",
      "headers": {
        "Authorization": "Bearer <token>",
        "X-Project-Id": "<project ID>"
      }
    }
  }
}
```

This file holds the header values as written, so the token sits in it. To keep it out, or
behind Cloudflare Access when the client cannot read headers from the environment, run the
[local stdio server](#run-it-locally-over-stdio) instead: its `config.toml` profile carries
the token and the Access service token.

Any other client that supports Streamable HTTP and custom headers connects the same way.

### Behind Cloudflare Access

Cloudflare Access signs browsers in interactively: an unauthenticated request is answered
with a `302` redirect to the Access login page. MCP clients do not follow that flow.

For browser sign-in, use `/mcp/<project-id>` on a deployment whose administrator enabled
Cloudflare Managed OAuth: Access serves the OAuth discovery an MCP client needs there. See
[Enable Remote MCP with Cloudflare Access](https://oqtopus-team.github.io/qdash/user-guide/setup/#enable-remote-mcp-with-cloudflare-access).

The rest of this section covers the bearer endpoint, exactly `/mcp`, which Managed OAuth does
not cover. On a redirect or a non-MCP answer a client starts MCP's own OAuth discovery
(`/.well-known/oauth-protected-resource`), which Access does not serve for `/mcp`, so the
connection fails. The bearer endpoint has two options behind Access:

- **Service token** (recommended): ask your QDash administrator for a Cloudflare Access
  service token (or create one and allow it in a Service Auth policy of the QDash
  application), and send it with every request in `CF-Access-Client-Id` and
  `CF-Access-Client-Secret`, next to the QDash bearer token. Access checks the service
  token; QDash still checks the user's token.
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

OpenCode (`opencode.json`), reading all three values from the environment:

```json
{
  "mcp": {
    "servers": {
      "qdash": {
        "type": "remote",
        "url": "https://qdash.example.com/mcp",
        "oauth": false,
        "headers": {
          "Authorization": "Bearer {env:QDASH_API_TOKEN}",
          "X-Project-Id": "<project ID>",
          "CF-Access-Client-Id": "{env:CF_ACCESS_CLIENT_ID}",
          "CF-Access-Client-Secret": "{env:CF_ACCESS_CLIENT_SECRET}"
        }
      }
    }
  }
}
```

## Run it locally over stdio

The `qdash-mcp` command serves the same tools and skills over stdio, connected with a profile
of your QDash client configuration instead of a per-request token. It needs Bun and a checkout
of this repository with dependencies installed and the workspace SDK built (`bun install` and
`bun run build:sdk` at the repository root).

```text
qdash-mcp [--profile <name>] [--config <path>] [--use-env] [--read-only] [--no-code-mode]
```

- No option: the `QDASH_*` environment when `QDASH_BASE_URL` is set, else
  `~/.config/qdash/config.toml` (or `$XDG_CONFIG_HOME/qdash/config.toml`) with its
  `default_profile`, else the legacy `config.ini` next to it.
- `--profile <name>`: that profile of the config file.
- `--config <path>`: another config file, `.toml` or legacy INI.
- `--use-env`: the `QDASH_*` variables (`QDASH_BASE_URL`, `QDASH_API_TOKEN`,
  `QDASH_CF_ACCESS_CLIENT_ID`, `QDASH_CF_ACCESS_CLIENT_SECRET`, ...).
- `--read-only`: offer the read-only tools (see [Writes and approval](#writes-and-approval)), plus
  `qdash_give_feedback` unless `QDASH_MCP_FEEDBACK=0` (see [Feedback](#feedback)).
- `--no-code-mode`: leave out `qdash_search` and `qdash_execute` (see [Code Mode](#code-mode)).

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

Antigravity (`~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "qdash": {
      "command": "bun",
      "args": ["/path/to/qdash/packages/qdash-mcp/src/cli.ts", "--profile", "lab"]
    }
  }
}
```

Standard output carries only MCP messages. Usage, errors, the log lines of each tool call (see
[Telemetry](#telemetry)), and
anything printed with `console` go to standard error. There, and in tool results and refusals,
these values are replaced by `[redacted]`: the profile's token, Cloudflare Access secret, and
password; the bearer token a username/password sign-in obtains; and the values of
`QDASH_TOKEN`, `QDASH_API_TOKEN`, `QDASH_PASSWORD`, `QDASH_CF_ACCESS_CLIENT_SECRET`, and the
variable `QDASH_PASSWORD_ENV` names.

## Run the remote endpoint on its own

`qdash-mcp serve` serves `/mcp` without the Agent Runtime, and `/health` (`200`, or `503` while it
drains for a shutdown). `qdash server start` runs it behind its Caddy, from the standalone binary
of the QDash release; `--mcp-path` names another binary and `--no-mcp` leaves it out.

```text
QDASH_BASE_URL=http://127.0.0.1:5714/api qdash-mcp serve [--host 127.0.0.1] [--port 8003]
```

`QDASH_MCP_HOST` and `QDASH_MCP_PORT` replace the defaults, `QDASH_WEB_URL` is the web UI address
for links, and `QDASH_MCP_READ_ONLY`, `QDASH_MCP_CODE_MODE`, `QDASH_MCP_FEEDBACK`, and
`QDASH_MCP_TELEMETRY` work as below. The server holds no
credential: every request carries its caller's QDash token.

`ENV`, the deployment's environment name (such as `staging`), tells an agent connected to several
QDash servers which one this is. The `initialize` answer carries it in the server title,
`QDash (staging)`, and in the first line of the instructions, with the web UI address and the
request's project. `qdash-mcp serve` refuses to start with an `ENV` that has control characters or
more than 128 characters; the Agent Runtime, which reads the same variable, ignores such a value.

`packages/qdash-mcp/scripts/build-binary.ts` compiles the command, its skills, and the Code Mode sandbox into
`packages/qdash-mcp/dist/qdash-mcp`, which needs neither Bun nor a checkout. A source checkout or a
beta of QDash has no released binary, so build one for it:

```sh
mise run build-client-ts && mise exec -- bun packages/qdash-mcp/scripts/build-binary.ts
qdash server start --mcp-path packages/qdash-mcp/dist/qdash-mcp
```

## What it offers

- **Tools**: the pi-qdash tools that
  [`tool-policy.ts`](../pi-qdash/extensions/lib/policy/tool-policy.ts) lists in
  `REMOTE_READ_TOOL_NAMES`: the audited read-only tools that code mode scripts may call, and
  the figure tools, which return figures as image content. Each is annotated
  `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`,
  `openWorldHint: false`, and returns pi-qdash's redacted text and image blocks. A tool's
  description ends with a `Guidance:` list of its pi-qdash `promptGuidelines`, leaving out
  any guideline that names a tool this server does not offer or a pi CLI feature.
- **Code Mode** (on by default): `qdash_search` and `qdash_execute`, which run one read-only
  analysis script over many reads in a sandbox. See [Code Mode](#code-mode).
- **Resources**: each skill under `packages/pi-qdash/skills/` as `qdash://skills/<skill>`
  (its `SKILL.md`), and its other Markdown documents as `qdash://skills/<skill>/<path>`, each
  described by its first heading and sentence. Read `qdash://skills/qdash` first.
  `qdash://guide/tool-routing` names the tools to start with per request type (stored values,
  diagnosis, measurement preparation), from pi-qdash's `tool-intents.ts`; the `initialize`
  instructions include the same guide. `qdash://environment` is JSON that names the connected
  QDash: `environment`, `webUrl`, and `projectId` when known, and whether `writesEnabled` and
  `codeMode` are on.
- **Skills over MCP**: the `io.modelcontextprotocol/skills` extension
  ([SEP-2640](https://modelcontextprotocol.io/seps/2640-skills-extension)), offered over MCP
  `2025-11-25`, the latest protocol version the MCP SDK this server uses supports. See
  [Skills over MCP](#skills-over-mcp).
- **Prompts**: read-only starting points a client can offer as commands. Each names only
  offered tools and `qdash://` resources; every argument is optional except `target`.

  | Prompt | Arguments | Does |
  | --- | --- | --- |
  | `chip-health` | `chipId` | Current state, degraded targets, and next checks of a chip |
  | `triage-execution` | `executionId`, `chipId` | Diagnose an execution's failed or warned tasks |
  | `investigate-target` | `target`, `chipId` | Recent behavior and drift of a qubit or coupling |
  | `calibration-guide` | `chipId`, `target`, `goal` | Plan calibration steps without running them |

## Skills over MCP

The server declares `io.modelcontextprotocol/skills` in the `extensions` of its `initialize`
capabilities. MCP `2026-07-28` and its `server/discover` are not supported yet; they will be
enabled once the MCP SDK supports them.

- `skills/list` returns every skill in one page, with its front matter and the URI, SHA-256
  digest, and size of each of its files. `skills/get` returns one skill by its
  `skill://<skill>/SKILL.md`.
- `resources/read` serves the same documents as `qdash://skills/...` under
  `skill://<skill>/<path>`. `resources/list` shows only the `qdash://` URIs.
- These results carry `resultType`, `ttlMs`, and `cacheScope`. An unknown `skill://` URI is an
  invalid-params error (`-32602`); any other unknown resource stays `-32002`.
- The optional `directoryRead` is not offered.

Only Markdown files (`.md`, up to 512 KiB each) are loaded. The extension requires an entry to
name every file of its skill, so a skill that holds anything else, such as a script, an image, a
symlink, or a hidden file, is left out of `skills/list` and `skill://`. So is one whose front
matter breaks the [Agent Skills specification](https://agentskills.io/specification) or cannot
be written as JSON unchanged. The Markdown documents of both stay available under `qdash://`.

## Writes and approval

Both modes offer writes without any setting: a reviewed write runs only after its user approves
that exact call in the MCP client, and a client that cannot ask its user cannot run one. pi-qdash's
[`tool-policy.ts`](../pi-qdash/extensions/lib/policy/tool-policy.ts) (`remoteToolKind`)
decides what is offered, with these MCP annotations:

| Kind | Tools | `readOnlyHint` | `destructiveHint` | `idempotentHint` |
| --- | --- | --- | --- | --- |
| Read | `REMOTE_READ_TOOL_NAMES` | true | false | true |
| Wait | `REMOTE_WAIT_TOOL_NAMES` (`qdash_wait_execution`, ...) | true | false | true |
| Proposal | `qdash_create_calibration_plan` | false | false | false |
| Feedback | `FEEDBACK_TOOL_NAMES` (`qdash_give_feedback`) | false | false | false |
| Session-granted write | `SESSION_GRANTED_WRITE_TOOL_NAMES` | false | false | false |
| Reviewed write | `REVIEWED_WRITE_TOOL_NAMES` | false | true | false |

Every tool has `openWorldHint: false`. `qdash_raw_get`, `qdash_config_info`,
`qdash_create_forum_image_reply` (it uploads files from the server's own disk), and every
unlisted tool stay refused.

To restrict a server to the read-only tools (and [feedback](#feedback)), start the stdio server with `--read-only`, or set
`QDASH_MCP_READ_ONLY=1` (or `true`, any case) in the environment of the stdio server or the
Agent Runtime. Read-only, the remote endpoint is stateless (see
[Security boundary](#security-boundary)).

- **Reviewed writes ask the user through MCP elicitation.** Before a reviewed write runs, the
  server snapshots its validated arguments (`canonicalArgs`), refuses a call QDash would refuse
  (`preApprovalProblems`), fetches the stored plan a `qdash_run_calibration` call names as the
  caller, and sends the client a review form with one `approve` checkbox. For new forum posts
  and replies, the form shows labeled fields and multiline text and requests a checked box
  on clients that support defaults. All other writes, including edits, start unchecked.
  The write runs once, with exactly the approved arguments and plan, only when the user accepts with `approve: true`. A decline, a cancel,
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
  `notifications/progress`: a tool's partial results, for a wait a note every 15 s that it
  still waits, and for `qdash_execute` a note per script tool call. Cancelling the request
  aborts the wait.
- **Sessions on the remote endpoint.** Elicitation and progress need a stream to the client,
  so `/mcp` keeps Streamable HTTP sessions (`Mcp-Session-Id`): `POST` creates one with
  `initialize`, `GET` opens its stream, and `DELETE` ends it. On `/mcp`, sessions
  belong to the bearer token and `X-Project-Id`. On `/mcp/<project-id>`, the API verifies the
  signed assertion on every request, so the same linked QDash user can continue after a token
  refresh. A running call then goes on with the refreshed assertion, so a write approved after
  the refresh is sent with it. Another owner or project gets `404`. A session keeps its
  credentials in memory until it closes. The two routes keep separate session stores, each with
  at most 64 open sessions, so a server with both holds up to 128. A session idle for 30 minutes
  is closed, and a shutdown closes them all.
  Every request of a session is checked with QDash again, like a stateless request.
  While the Agent Runtime drains for a shutdown, `/mcp` starts no new work and answers `503`,
  except that a session's owner can still send JSON-RPC responses (an approval answer) and
  `notifications/cancelled` for calls already running, and `DELETE` the session.

Approval messages, progress messages, and errors are scrubbed like tool results.

## Feedback

`qdash_give_feedback` lets an agent report a problem with QDash itself, or with these tools, as a
thread in the project's Forum. The MCP instructions distinguish problems the agent encounters
from suggestions it offers to share on a researcher's behalf. For the latter, the agent should
finish the task, offer a draft at most once per session, and wait for agreement even in `auto`.
The client follows this guidance. The server enforces the two switches below.

- **Deployment.** `QDASH_MCP_FEEDBACK=0` (or `false`, any case) turns it off for everyone: the tool
  is not listed and a direct call is refused. Set it for the stdio server, `qdash-mcp serve`, or the
  Agent Runtime, and for the QDash API, which then refuses reports from any client. Compose passes
  `.env` to both.
- **User and project.** Each project member chooses for their own agents in **Settings → Agent
  Integration**. The server reads the mode for each listing and call, and the API enforces it.

| Mode | `tools/list` | A call |
| --- | --- | --- |
| `off` | Leaves the tool out | Answers that nothing was recorded |
| `ask` (default) | Lists the tool | Shows the redacted report in an elicitation form and posts it once the user approves. Without form elicitation, returns the report as a draft to post by hand |
| `auto` | Lists the tool | Posts the report without asking, also for clients without elicitation |

Feedback is the only write a read-only server (`QDASH_MCP_READ_ONLY=1`) offers, and it can only call
`POST /forum/agent-feedback`. (The server itself also sends [usage counts](#usage-counts).) Ordinary Forum writes and hardware operations stay unavailable
there, and keep their per-call approval otherwise. The read-only remote endpoint has no sessions, so
it cannot ask: `ask` returns a draft there, and `auto` posts.

The server scrubs the caller's secrets from a report and adds the client's name, when it knows it,
and its own version. With [telemetry](#telemetry) on, it also adds the session's latest calls, up to
12 without the feedback calls: the `tool`, `outcome`, `error_code`, `duration_ms`, `response_bytes`,
and `truncated` of a log line, whether a script made the call (`source`), and how many failed calls
of the same tool came right before it (`retry_count`, always 0 for `(refused)`, whose names are not
kept). The approval form lists them. The read-only
remote endpoint builds a server per request, so its reports carry no calls.

QDash adds a report of a problem that already has an unresolved thread in the project to that
thread, and the answer says how often the problem was reported. One session sends at most 3 reports; drafts and declined reports do not count.
QDash accepts at most 10 per hour and 30 per day from a user in a project. A declined report, a
reached limit, a report QDash does not allow (403), or a QDash that fails or does not answer returns a message telling the agent to
continue its task, not an error.

## Telemetry

The server logs one JSON line per tool call, next to its plain
`[qdash-mcp] tools/call <tool> <outcome> <duration>` line, whether or not the agent ever reports
feedback. The stdio server logs to standard error; `qdash-mcp serve` and the Agent Runtime log with
their other messages.

```json
{"event":"mcp.tool_call","timestamp":"2026-01-01T00:00:00.000Z","mcp_version":"1.13.0","client_name":"claude-code","tool":"qdash_list_task_results","outcome":"ok","duration_ms":120,"response_bytes":18342,"truncated":true}
```

| Field | Value |
| --- | --- |
| `event` | `mcp.tool_call` for a call of the client, one MCP round trip; `mcp.code_mode_nested_call` for a call a `qdash_execute` script made |
| `timestamp` | When the call ended, in UTC |
| `mcp_version` | Version of this server; `dev` from a checkout, `unknown` when it is not of the form `1.13.0` or `1.13.0-rc.1` |
| `client_name` | Name the client gave in `initialize`, if it is a product's name and perhaps its version, such as `codex` or `claude-code/2.1`. Any other text, such as one with an address, a path, or a credential, is left out whole |
| `tool` | One of the server's tools, or `(refused)` for any other name |
| `outcome` | `ok` or `error`; also `error` for feedback that was not recorded, although the agent gets no error |
| `error_code` | Category of the failure; left out for `ok` |
| `duration_ms` | Time until the call ended, including the wait for an approval |
| `response_bytes` | UTF-8 size of the result content as JSON, 0 without one. For a script's call, of the data QDash returned, also when a [limit](#limits) kept it from the script and the `calls` of the answer say 0 `bytes` |
| `truncated` | `true` when the result left data out (cut text, or a page with more after it), `false` when it says it did not, `null` when unknown and for a failed call |

Count `mcp.tool_call` and `mcp.code_mode_nested_call` separately: a script's calls happen within the
round trip of its `qdash_execute`, which is an `mcp.tool_call` of its own.

| `error_code` | Meaning |
| --- | --- |
| `unknown_tool` | The server does not offer the tool |
| `validation_error` | Invalid arguments, a malformed `tools/call`, one that asks for a task, which this server does not support, or a 400 or 422 from QDash |
| `unauthorized`, `forbidden`, `not_found`, `rate_limited` | A 401, 403, 404, or 429 from QDash; `forbidden` also for feedback the user turned off, `rate_limited` for feedback past the session's limit |
| `timeout`, `cancelled` | The call or its script ran out of time, or was cancelled |
| `not_approved` | A reviewed write or feedback the user did not approve, or the client could not ask about |
| `code_mode_limit` | A [limit](#limits) of Code Mode |
| `script_error` | The script itself failed |
| `upstream_error` | Any other failed answer of QDash, or none |
| `internal_error` | Anything else |

A message the transport rejects before it is a request, such as invalid JSON or a `_meta` that breaks
the JSON-RPC schema (`-32700`), is no tool call and has no line.

A line never holds arguments, results, scripts, credentials, or error text. The read-only remote
endpoint is stateless, so its lines never name the client.

`QDASH_MCP_TELEMETRY=0` (or `false`, any case) in the environment of the stdio server,
`qdash-mcp serve`, or the Agent Runtime turns telemetry off: no JSON lines, no session calls in
feedback, and no [usage counts](#usage-counts). The plain line stays. In code, pass
`enableTelemetry: false`.

### Usage counts

With telemetry on, the server also reports each call to QDash (`POST /mcp-usage/events`), as the
caller. A call counts in the project it worked in: the connection's own (`X-Project-Id`, or the
profile's), else the user's default. The default is settled once, before the tool runs, and every
request of the call, those of a Code Mode script included, names it, so choosing another default
meanwhile splits neither the call nor its report. The remote endpoint learns it from the token check it
makes anyway; the stdio server asks `GET /auth/me` first, for 2 seconds at most, a sign-in included. When the default is not
known, the call runs without one settled and is not reported. The project is settled with telemetry
off too; nothing is reported then.

A report holds the `tool`, `source`, `outcome`, `error_code`, `duration_ms`, `response_bytes`,
`truncated`, and `retry_count` of each call, this server's version, and the client's name. QDash adds them to hourly counts, keeps those for 90 days, and does not
store who called.

Reports never fail a call, and sending them delays none. A session collects its calls for 10 seconds and sends the rest
when it closes; the read-only remote endpoint sends one report per request, after the response, without
a client name or retries. A report that fails or takes longer than 3 seconds is dropped, without a log
line. When QDash answers 403, 404, or 405, such as a QDash older than the route, the session stops
reporting for that project. At most 500 calls wait at a time. Closing waits at most a second, then
cancels the requests still open.

`createQDashMcpHandler` reports by itself. `createQDashStdioServer` reports only to the `usage` it is
given: create it with `createUsageReporter`, and call its `close()` after the server closed, as the
`qdash-mcp` command does.

The project's owners read the counts with `qdash_get_mcp_usage_summary`, also on a read-only server and
from a Code Mode script; anyone else gets an error (403 from QDash). It ranks tools by errors,
truncation, oversized responses (64 KiB or more), calls, or largest response, per source and server
version, each count with its denominator. The `mcp-usage-review` skill
(`qdash://skills/mcp-usage-review`) turns the counts and the agents' reports in the Forum
(`qdash_list_forum_posts` with `source: "agent_feedback"`) into one reproduced problem and a verified
change.

System administrators can call `qdash_get_admin_mcp_usage_summary` and
`qdash_get_admin_mcp_usage_timeseries` with an explicit `projectId`. Use `"all"` for combined
counts or a specific ID for one project. The filter leaves the connection's selected project
unchanged. Use the same ISO 8601 `since` and exclusive `until` on both reads. Separate
`source: "mcp"` from `source: "code_mode"` when counting client round trips.

## Code Mode

Prefer Code Mode for a single large result, statistics, or an analysis that combines several
reads. For example, to find median T1 across a chip, call `qdash_get_chip_metrics` inside
`qdash_execute` and return only the median and the number of valid measurements. The full
result stays in the sandbox and must fit the [per-call limit](#limits). Use direct tools for
small lookups.

Both transports offer Code Mode by default, including on read-only servers. Turn it off with any of:

- `QDASH_MCP_CODE_MODE=0` (or `false`, any case) in the environment of the stdio server or the
  Agent Runtime; any other value, or none, keeps it on;
- `--no-code-mode` on the stdio server;
- `enableCodeMode: false` on `createQDashMcpHandler`, `createQDashStdioServer`, or
  `remoteToolCatalog`. The `codeMode` option sets its limits.

Off, `qdash_search` and `qdash_execute` are not listed, a call to either is refused with
`isError: true`, and the instructions leave out their paragraph. With Code Mode on, the chip metrics,
time series, and task result tools suggest processing large responses in the sandbox. Write
approvals stay the same. The stdio server and the Agent Runtime log at startup whether Code Mode
is on. With Code Mode on, two more tools are listed, both annotated
`readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`:

- **`qdash_search`** `{ query?, toolNames?, limit? }` shows the tools a script can call: an
  index without arguments, the best matches for `query` (`limit` 1 to 50, default 15), or the
  whole documentation and TypeScript signature of each of `toolNames`. It never shows a tool
  a script cannot call.
- **`qdash_execute`** `{ code, timeoutMs? }` runs `code`, the body of an async JavaScript
  function, and answers with JSON: `{ ok, result, output, calls, stats }`. The script calls
  tools as `await tools.<name>(args)`. Each call resolves to the tool's structured data, the
  JSON its text summarizes, not cut at the 20,000-character text cap. A failed call rejects
  with an `Error`. `calls` lists each call's `name`, `status`, `durationMs`, `bytes`, and
  `error`. When the request carries `_meta.progressToken`, the server sends
  `notifications/progress` as each tool call starts and ends, such as
  `qdash_list_task_results: call 3/50 ok in 120 ms`: the tool name, the call's place against
  `maxToolCalls`, its status, and its duration, never its arguments or data. Cancelling the
  request stops the script and aborts the QDash requests its calls have in flight.

### What a script can reach

Scripts run in [`@earendil-works/pi-codemode`](https://www.npmjs.com/package/@earendil-works/pi-codemode)'s
`CodemodeSandbox`: a QuickJS VM compiled to WebAssembly, in its own worker thread, with no
`process`, `Bun`, `fetch`, `require`, `import`, timers, environment, or files. Its only
capability is the `tools` object.

- **Strict read-only tools.** `tools` holds only the tools pi-qdash's
  [`tool-policy.ts`](../pi-qdash/extensions/lib/policy/tool-policy.ts) lists in
  `NESTED_READ_TOOL_NAMES` that remote MCP also offers as reads (`isRemoteReadTool`), minus
  every write, session-granted write, plan proposal (`qdash_create_calibration_plan`), wait,
  figure tool, and refused read (`qdash_raw_get`, `qdash_config_info`); see
  `isCodeModeScriptTool`. Nothing a script runs needs or asks for an approval.
- **Caller scope.** Every call drops `profile`, `configPath`, and `useEnv`, is validated and
  coerced with the tool's own schema, and runs in the caller's connection scope: the remote
  caller's token and `X-Project-Id`, or the stdio server's profile.
- **Scrubbing.** Results are pi-qdash's redacted data, and the caller's secrets, raw or
  JSON-escaped, are scrubbed again from that data, from errors, from the answer, and from
  everything `qdash_search` echoes back.
- **Fail-closed isolation.** If the QuickJS WebAssembly module cannot be loaded or the worker
  cannot start, `qdash_execute` answers `isError: true` saying sandbox isolation is
  unavailable, and runs nothing. There is no fallback to `eval`, `Function`, `node:vm`, or any
  host JavaScript. `qdash_search` keeps working.

### Limits

Each breach fails the call with `isError: true` and an `error` that names the limit. The
answer keeps the output and the call trace captured until then. Nothing is cut short or
turned into empty data. Override any limit with the `codeMode` option.

| Option | Default | Breach |
| --- | --- | --- |
| `maxCodeBytes` | 32 KiB | The script is refused before it runs |
| `defaultTimeoutMs` / `maxTimeoutMs` | 30 s / 60 s | `timeout`; a larger `timeoutMs` is refused, not shortened |
| `memoryLimitBytes` | 64 MiB | `memory_limit` (`InternalError: out of memory` in the VM, also while the returned value is serialized). Best effort: a script that itself throws `new InternalError("out of memory")` is reported the same way; any other error with that text is `script` |
| `maxToolCalls` | 50 | `call_limit`, even when the script catches the refusal |
| `maxCallResultBytes` | 512 KiB | `call_result_limit`, even when the script catches the refusal; narrow the request |
| `maxTotalInputBytes` | 4 MiB | `input_limit`, even when the script catches the refusal |
| `maxOutputBytes` | 32 KiB (at least 1 KiB) | `output_limit` with the answer's size and the limit; result, output, and an oversized error are left out or cut with a note, never sliced. Applies to every answer, errors included |
| `maxConcurrentExecutions` | 4 per server | The script is refused before it runs |

A cancelled request aborts the script and its running tool calls; those calls are reported
as `cancelled`.

A script may start with an options line, `// @options: {"timeout_ms": 10000}`, instead of
passing `timeoutMs`. Giving both, a `timeout_ms` above `maxTimeoutMs`, `max_output_tokens`
(the answer is bounded in bytes instead), or a malformed or misplaced options line is refused
before the script runs.

A returned `NaN`, `Infinity`, or `-Infinity`, anywhere in the returned value, fails the
script with a `TypeError` naming its path, such as `NaN at result.b.c[1]`: JSON would turn it
into `null`, which reads as a missing measurement. Return `null` for a missing value.

### Example: T1 drift across two windows

This script compares the median T1 of every qubit of chip `A64` before and after a change,
with two reads, and returns only the qubits that drifted by more than 20%, each with the
executions to trace it back to:

```js
const windows = {
  before: ["2026-11-01T00:00:00Z", "2026-11-08T00:00:00Z"],
  after: ["2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z"],
};
const series = async ([startAt, endAt]) =>
  (await tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", startAt, endAt })).data;
const [before, after] = await Promise.all([series(windows.before), series(windows.after)]);
const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
};
const measured = (points) => (points ?? []).filter((point) => typeof point.value === "number");
const rows = [];
const missing = [];
for (const qid of new Set([...Object.keys(before), ...Object.keys(after)])) {
  const a = measured(before[qid]);
  const b = measured(after[qid]);
  if (a.length === 0 || b.length === 0) {
    missing.push(qid);
    continue;
  }
  const medianBefore = median(a.map((point) => point.value));
  const medianAfter = median(b.map((point) => point.value));
  rows.push({
    qid,
    median_before: medianBefore,
    median_after: medianAfter,
    drift: (medianAfter - medianBefore) / medianBefore,
    execution_ids: [...new Set(b.map((point) => point.execution_id))].slice(-3),
  });
}
return {
  compared: rows.length,
  missing,
  outliers: rows.filter((row) => Math.abs(row.drift) > 0.2),
};
```

Send it as `qdash_execute` `{ "code": "<the script>" }`. The test suite runs this analysis
(`test/code-mode.test.mjs`) against a fake QDash with 32 qubits and 12 points per qubit and
window, about 110,000 characters of source data:

| Approach | MCP round trips | Model-visible bytes |
| --- | --- | --- |
| Direct calls: `qdash_get_timeseries` for a whole window is cut at 20,000 characters, so a client pages per qubit and window | 65 | about 186,000 |
| Code Mode: one `qdash_search` for the signature, one `qdash_execute` | 2 | about 2,700 |

Both give the same counts, medians, outliers, and execution IDs.

## Security boundary

These rules describe the remote endpoint; [Writes and approval](#writes-and-approval) adds
what applies to writes and sessions. The local stdio server keeps the same fail-closed tool
set, schemas, and output scrubbing, but connects as the profile it was started with.

- **Fail-closed.** Only the tools the policy lists are listed or run: with writes (the
  default) the kinds in the table above, read-only (`QDASH_MCP_READ_ONLY=1`) the tools in
  `REMOTE_READ_TOOL_NAMES`, plus `qdash_search` and `qdash_execute` unless
  [Code Mode](#code-mode) is turned off, and `qdash_give_feedback` unless [feedback](#feedback) is. A direct `tools/call` of any other name returns `isError: true`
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
  Its QDash API URL, the web URL for links in tool results, and the environment name are
  handler options; the Agent Runtime sets them once at startup from its own `QDASH_BASE_URL`,
  `QDASH_WEB_URL`, and `ENV`.
- **No connection arguments.** `profile`, `configPath`, and `useEnv` are removed from every
  offered schema and dropped from every call, so a caller cannot redirect the server to
  another QDash or make it read a local file.
- **Isolation.** Each session (each request, read-only) gets its own MCP server instance, and
  its tools run in a pi-qdash connection scope (`AsyncLocalStorage`): concurrent sessions and
  requests never share a token, project, or QDash context.
- **No secrets in output.** Tokens are never logged; logs hold only facts about a call
  ([Telemetry](#telemetry)).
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
mise run build-client-ts
bun run --filter '@oqtopus-team/qdash-mcp' check
bun run --filter '@oqtopus-team/qdash-mcp' test
```

`mise exec -- ./scripts/ci.sh ci-pi-packages` runs both. The tests start a fake QDash API and talk to the server
with the MCP SDK's own client, over HTTP, over stdio against a temporary `config.toml`, and
in memory; no QDash or hardware is needed.
