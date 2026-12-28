import { codexToml, mcpInstance } from "./mcpInstance";

/** Setup prompts that a user pastes into an external AI agent to connect it to QDash. */

export type ConnectionMode = "standard" | "cloudflare";

export interface AgentConnection {
  environment?: string;
  apiUrl: string;
  /** The Remote MCP endpoint, such as `https://qdash.example.com/mcp`. */
  mcpUrl: string;
  /** Empty for the user's default project. */
  projectId: string;
  mode: ConnectionMode;
}

export interface McpAgent {
  id: string;
  label: string;
  transport: string;
  configPath: string;
  note: string;
  buildPrompt: (connection: AgentConnection) => string;
}

const FALLBACK_ORIGIN = "http://127.0.0.1:5714";
const PROFILE = "qdash";
const STDIO_CLI = "<QDash checkout>/packages/qdash-mcp/src/cli.ts";

/** The origin that serves QDash; opaque origins such as `file://` read as the local default. */
export function resolveWebOrigin(): string {
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  return /^https?:\/\//.test(origin) ? origin : FALLBACK_ORIGIN;
}

/** The endpoints of the QDash at `origin`; `apiBaseUrl` is a path on it or another origin. */
export function resolveEndpoints(
  origin: string,
  apiBaseUrl: string,
): Pick<AgentConnection, "apiUrl" | "mcpUrl"> {
  return {
    apiUrl: new URL(apiBaseUrl || "/api", origin).href.replace(/\/$/, ""),
    mcpUrl: `${origin}/mcp`,
  };
}

/** Whether `origin` is an HTTPS address off this machine, which Cloudflare Access may guard. */
export function isRemoteHttpsOrigin(origin: string): boolean {
  const { protocol, hostname } = new URL(origin);
  return (
    protocol === "https:" &&
    !["localhost", "127.0.0.1", "[::1]"].includes(hostname) &&
    !hostname.endsWith(".local")
  );
}

function fenced(language: string, code: string): string {
  return `\`\`\`${language}\n${code}\n\`\`\``;
}

function json(value: unknown): string {
  return fenced("json", JSON.stringify(value, null, 2));
}

function paragraphs(...parts: (string | false)[]): string {
  return parts.filter((part) => part !== false).join("\n\n");
}

/** What is being connected, and the variables that hold its secrets. */
function connectionSection(connection: AgentConnection, endpoint: string): string {
  const { projectId, mode } = connection;
  const { token, clientId, secret } = mcpInstance(connection);
  return [
    endpoint,
    projectId ? `Project ID: ${projectId}` : "Project: my default project (send no project ID)",
    "",
    "Environment variables that I set myself:",
    `- ${token}: my QDash API token, from QDash Settings > API Token`,
    ...(mode === "cloudflare"
      ? [
          `- ${clientId} and ${secret}: a Cloudflare Access service token from my QDash administrator (interactive Access login does not work for this client)`,
        ]
      : []),
  ].join("\n");
}

const SECRET_RULES = [
  "Rules:",
  "- Never write the value of a token or secret into any configuration file, and never print one. Refer to the environment variables by name.",
  "- If a variable is not set, stop and ask me to set it. Do not ask me to paste its value into this chat.",
  "- Keep every existing entry of the files you edit.",
].join("\n");

function mcpRules(connection: AgentConnection) {
  return paragraphs(
    SECRET_RULES,
    `Check for an existing "${mcpInstance(connection).name}" entry before editing. Reuse an identical configuration. Check for credential variable names already used by another instance and stop on a conflict. If any setting differs, stop and ask me to choose another environment name in QDash. Never replace another connection or its credentials.`,
  );
}

function verifyMcp(connection: AgentConnection) {
  const { name } = mcpInstance(connection);
  return [
    `Use only MCP server "${name}" for the QDash instance at ${new URL(connection.mcpUrl).origin} (${connection.projectId ? "project " + connection.projectId : "default project"}). Never fall back to another server.`,
    "Read qdash://skills/qdash for workflow guidance. Check qdash://environment when available. Compare webUrl and projectId when reported with the requested origin and explicit project. Stop on mismatch and report any unconfirmed fields.",
    "Make a single read-only qdash_list_chips call. Report the server name and chip IDs. Make no writes.",
  ].join("\n");
}

function reloadMcp(connection: AgentConnection) {
  return paragraphs(
    "Reload MCP after setup. If a restart is required, tell me to restart and use the verification prompt.",
    verifyMcp(connection),
  );
}

/** The Remote MCP headers, with each secret written by `env` as a reference to its variable. */
function headerReferences(
  connection: AgentConnection,
  env: (name: string) => string,
): Record<string, string> {
  const { projectId, mode } = connection;
  const { token, clientId, secret } = mcpInstance(connection);
  return {
    Authorization: `Bearer ${env(token)}`,
    ...(projectId ? { "X-Project-Id": projectId } : {}),
    ...(mode === "cloudflare"
      ? {
          "CF-Access-Client-Id": env(clientId),
          "CF-Access-Client-Secret": env(secret),
        }
      : {}),
  };
}

/** A `config.toml` profile, shared by Pi, the SDKs, and the local MCP server. */
function profileToml(connection: AgentConnection): string {
  const { apiUrl, projectId } = connection;
  const { name, token } = mcpInstance(connection);
  return fenced(
    "toml",
    [
      `[${name}]`,
      `base_url = ${JSON.stringify(apiUrl)}`,
      `api_token_env = "${token}"`,
      ...(projectId ? [`project_id = ${JSON.stringify(projectId)}`] : []),
    ].join("\n"),
  );
}

/** Setup prompt for Pi with the native `pi-qdash` extension. */
export function buildPiPrompt(connection: AgentConnection): string {
  const { apiUrl, projectId, mode } = connection;
  return paragraphs(
    "Set up the Pi CLI with the native QDash extension (@oqtopus-team/pi-qdash) on this machine.",
    connectionSection(connection, `QDash API URL: ${apiUrl}`),
    SECRET_RULES,
    [
      "1. Install Pi if the pi command is missing (it needs Node.js 22.19.0 or later), then the extension:",
      "",
      fenced(
        "bash",
        "npm install -g --ignore-scripts @earendil-works/pi-coding-agent\npi install npm:@oqtopus-team/pi-qdash",
      ),
    ].join("\n"),
    mode === "standard"
      ? [
          `2. Add this profile to ~/.config/qdash/config.toml. If the file has no default_profile, set default_profile = "${PROFILE}" at its top. Never write secrets directly into this file.`,
          "",
          profileToml(connection),
        ].join("\n")
      : [
          "2. Connect through environment variables, because ~/.config/qdash/config.toml cannot refer to a variable for the Cloudflare Access secret. Never write secrets directly into that file. Export these in the shell that starts pi, after the variables above:",
          "",
          fenced(
            "bash",
            [
              `export QDASH_BASE_URL=${JSON.stringify(apiUrl)}`,
              ...(projectId ? [`export QDASH_PROJECT_ID=${JSON.stringify(projectId)}`] : []),
              'export QDASH_CF_ACCESS_CLIENT_ID="$CF_ACCESS_CLIENT_ID"',
              'export QDASH_CF_ACCESS_CLIENT_SECRET="$CF_ACCESS_CLIENT_SECRET"',
            ].join("\n"),
          ),
        ].join("\n"),
    `3. Start pi and verify the connection with a single read-only qdash_list_chips call${
      mode === "standard" ? ` using the profile "${PROFILE}"` : ""
    }. Make no writes.`,
  );
}

export function buildVerifyPrompt(connection: AgentConnection): string {
  return paragraphs(
    "Only read: make no writes, change no configuration, and print no tokens or secrets.",
    verifyMcp(connection),
    "If a step fails, suggest a fix without applying it.",
  );
}

/** The steps that run `qdash-mcp` over stdio from the desktop client's `configPath`. */
function stdioSteps(connection: AgentConnection, configPath: string): string {
  const { apiUrl, projectId, mode } = connection;
  const { name, token, clientId, secret } = mcpInstance(connection);
  const viaProfile = mode === "standard";
  const command = viaProfile
    ? `exec bun '${STDIO_CLI}' --profile ${name}`
    : `export QDASH_API_TOKEN="$${token}" QDASH_CF_ACCESS_CLIENT_ID="$${clientId}" QDASH_CF_ACCESS_CLIENT_SECRET="$${secret}"; exec bun '${STDIO_CLI}' --use-env`;
  const server = {
    command: "/bin/zsh",
    args: ["-lc", command],
    ...(viaProfile
      ? {}
      : { env: { QDASH_BASE_URL: apiUrl, ...(projectId ? { QDASH_PROJECT_ID: projectId } : {}) } }),
  };
  return paragraphs(
    "1. Find my checkout of https://github.com/oqtopus-team/qdash (ask me where it is, or whether to clone it) and run `bun install`, then `bun run build:sdk`, at its root. Bun is required.",
    viaProfile
      ? `2. Add this profile (stop if a different profile already uses this name) to ~/.config/qdash/config.toml:\n\n${profileToml(connection)}`
      : "2. Do not use a ~/.config/qdash/config.toml profile: it cannot refer to a variable for the Cloudflare Access secret. The entry below connects through environment variables instead.",
    `3. Add this server to ${configPath}, with the real checkout path:\n\n${json({ mcpServers: { [name]: server } })}`,
    "A desktop app does not inherit variables exported in a terminal, so the entry starts the server through a login shell. Check that a login shell (`zsh -lc`) sees bun and the variables above without printing their values. On another OS or shell, adapt the command the same way; do not copy secret values into the env block.",
  );
}

/** The Remote MCP and local stdio clients, in tab order. */
export const MCP_AGENTS = [
  {
    id: "codex",
    label: "Codex (CLI & App)",
    transport: "Streamable HTTP",
    configPath: "~/.codex/config.toml",
    note: "The CLI and the app share this file, which names the environment variables to read.",
    buildPrompt: (connection) => {
      const { mcpUrl } = connection;
      const toml = codexToml(connection);
      return paragraphs(
        `Add the QDash Remote MCP server to Codex as "${mcpInstance(connection).name}".`,
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${mcpUrl}`),
        mcpRules(connection),
        `Merge this table into ~/.codex/config.toml:\n\n${fenced("toml", toml)}`,
        "The Codex app may not see variables exported only in a terminal. If I use the app, help me make them available to it without storing their values in config.toml.",
        reloadMcp(connection),
      );
    },
  },
  {
    id: "claude-code",
    label: "Claude Code",
    transport: "Streamable HTTP",
    configPath: ".mcp.json",
    note: "Claude Code expands environment variables in the headers when it connects, so the file holds only their names.",
    buildPrompt: (connection) =>
      paragraphs(
        `Add the QDash Remote MCP server to Claude Code as "${mcpInstance(connection).name}".`,
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${connection.mcpUrl}`),
        mcpRules(connection),
        `Merge this entry into the project's .mcp.json:\n\n${json({
          mcpServers: {
            [mcpInstance(connection).name]: {
              type: "http",
              url: connection.mcpUrl,
              headers: headerReferences(connection, (name) => `\${${name}}`),
            },
          },
        })}`,
        "If you use `claude mcp add --transport http --scope project` instead, put each --header in single quotes so the shell does not expand the token reference.",
        reloadMcp(connection),
      ),
  },
  {
    id: "opencode",
    label: "OpenCode",
    transport: "Streamable HTTP",
    configPath: "opencode.json",
    note: "OpenCode replaces {env:NAME} with the environment variable when it loads the file.",
    buildPrompt: (connection) => {
      const server = {
        type: "remote",
        url: connection.mcpUrl,
        oauth: false,
        headers: headerReferences(connection, (name) => `{env:${name}}`),
      };
      return paragraphs(
        `Add the QDash Remote MCP server to OpenCode as "${mcpInstance(connection).name}".`,
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${connection.mcpUrl}`),
        mcpRules(connection),
        `Merge this entry into the project's opencode.json (or opencode.jsonc):\n\n${json({
          mcp: { servers: { [mcpInstance(connection).name]: server } },
        })}`,
        'This is the OpenCode V2 layout. Check the installed version first: V1 has no "servers" level, so there the server entry goes directly under "mcp".',
        reloadMcp(connection),
      );
    },
  },
  {
    id: "antigravity",
    label: "Antigravity",
    transport: "Streamable HTTP, or local stdio",
    configPath: "~/.gemini/config/mcp_config.json",
    note: "Use the local stdio server (qdash-mcp) if Antigravity cannot read headers from environment variables, or behind Cloudflare Access.",
    buildPrompt: (connection) => {
      const { mcpUrl, mode } = connection;
      const configPath = "~/.gemini/config/mcp_config.json";
      return paragraphs(
        `Add the QDash MCP server to Antigravity as "${mcpInstance(connection).name}".`,
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${mcpUrl}`),
        mcpRules(connection),
        mode === "standard"
          ? `Remote option: only if this Antigravity version documents environment variables in MCP headers, add the named server to ${configPath} with "serverUrl" set to the endpoint above, and an Authorization header (Bearer, from ${mcpInstance(connection).token})${
              connection.projectId ? " and an X-Project-Id header" : ""
            } under "headers". Otherwise the token would have to be stored in the file, so use the local stdio server instead:`
          : "Behind Cloudflare Access, use the local stdio server instead of the endpoint, so that no secret has to be stored in the MCP configuration:",
        stdioSteps(connection, configPath),
        reloadMcp(connection),
      );
    },
  },
  {
    id: "claude-desktop",
    label: "Claude Desktop (Local stdio)",
    transport: "Local stdio (qdash-mcp)",
    configPath: "claude_desktop_config.json",
    note: "For desktop apps that cannot read HTTP headers from environment variables. The server runs on your machine and needs Bun and a QDash checkout.",
    buildPrompt: (connection) =>
      paragraphs(
        `Add the local QDash MCP server (qdash-mcp, over stdio) to Claude Desktop as "${mcpInstance(connection).name}".`,
        connectionSection(connection, `QDash API URL: ${connection.apiUrl}`),
        mcpRules(connection),
        stdioSteps(
          connection,
          "claude_desktop_config.json (on macOS, ~/Library/Application Support/Claude/claude_desktop_config.json)",
        ),
        reloadMcp(connection),
      ),
  },
] as const satisfies readonly McpAgent[];

export type McpAgentId = (typeof MCP_AGENTS)[number]["id"];
