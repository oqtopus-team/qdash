/** Setup prompts that a user pastes into an external AI agent to connect it to QDash. */

export type ConnectionMode = "standard" | "cloudflare";

export interface AgentConnection {
  /** The QDash API, such as `https://qdash.example.com/api`. */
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
function connectionSection({ projectId, mode }: AgentConnection, endpoint: string): string {
  return [
    endpoint,
    projectId ? `Project ID: ${projectId}` : "Project: my default project (send no project ID)",
    "",
    "Environment variables that I set myself:",
    "- QDASH_API_TOKEN: my QDash API token, from QDash Settings > API Token",
    ...(mode === "cloudflare"
      ? [
          "- CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET: a Cloudflare Access service token from my QDash administrator (interactive Access login does not work for this client)",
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

const MCP_VERIFY = [
  "When the server is configured, reload it (tell me if I need to restart this client), then:",
  "1. Read the MCP resource qdash://skills/qdash for QDash workflow guidance.",
  "2. Verify the connection with a single read-only qdash_list_chips call. Make no writes.",
].join("\n");

/** The Remote MCP headers, with each secret written by `env` as a reference to its variable. */
function headerReferences(
  { projectId, mode }: AgentConnection,
  env: (name: string) => string,
): Record<string, string> {
  return {
    Authorization: `Bearer ${env("QDASH_API_TOKEN")}`,
    ...(projectId ? { "X-Project-Id": projectId } : {}),
    ...(mode === "cloudflare"
      ? {
          "CF-Access-Client-Id": env("CF_ACCESS_CLIENT_ID"),
          "CF-Access-Client-Secret": env("CF_ACCESS_CLIENT_SECRET"),
        }
      : {}),
  };
}

/** A `config.toml` profile, shared by Pi, the SDKs, and the local MCP server. */
function profileToml({ apiUrl, projectId }: AgentConnection): string {
  return fenced(
    "toml",
    [
      `[${PROFILE}]`,
      `base_url = ${JSON.stringify(apiUrl)}`,
      'api_token_env = "QDASH_API_TOKEN"',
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

/** Prompt that checks a finished setup, in Pi or in an MCP client, with reads only. */
export function buildVerifyPrompt(): string {
  return [
    "Check that this agent is connected to QDash. Only read: make no writes, change no configuration, and print no tokens or secrets.",
    "",
    "1. Check that the QDash skills are available. In Pi, confirm that the qdash skill is loaded. In an MCP client, read the resource qdash://skills/qdash.",
    "2. Make a single read-only qdash_list_chips call.",
    "3. Report whether each step worked and which chips you found. If a step failed, show the error and suggest a fix, but do not apply it.",
  ].join("\n");
}

/** The steps that run `qdash-mcp` over stdio from the desktop client's `configPath`. */
function stdioSteps(connection: AgentConnection, configPath: string): string {
  const { apiUrl, projectId, mode } = connection;
  const viaProfile = mode === "standard";
  const command = viaProfile
    ? `exec bun '${STDIO_CLI}' --profile ${PROFILE}`
    : `export QDASH_CF_ACCESS_CLIENT_ID="$CF_ACCESS_CLIENT_ID" QDASH_CF_ACCESS_CLIENT_SECRET="$CF_ACCESS_CLIENT_SECRET"; exec bun '${STDIO_CLI}' --use-env`;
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
      ? `2. Add this profile to ~/.config/qdash/config.toml:\n\n${profileToml(connection)}`
      : "2. Do not use a ~/.config/qdash/config.toml profile: it cannot refer to a variable for the Cloudflare Access secret. The entry below connects through environment variables instead.",
    `3. Add this server to ${configPath}, with the real checkout path:\n\n${json({ mcpServers: { qdash: server } })}`,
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
      const { mcpUrl, projectId, mode } = connection;
      const toml = [
        "[mcp_servers.qdash]",
        `url = ${JSON.stringify(mcpUrl)}`,
        'bearer_token_env_var = "QDASH_API_TOKEN"',
        ...(projectId ? [`http_headers = { "X-Project-Id" = ${JSON.stringify(projectId)} }`] : []),
        ...(mode === "cloudflare"
          ? [
              'env_http_headers = { "CF-Access-Client-Id" = "CF_ACCESS_CLIENT_ID", "CF-Access-Client-Secret" = "CF_ACCESS_CLIENT_SECRET" }',
            ]
          : []),
      ].join("\n");
      return paragraphs(
        'Add the QDash Remote MCP server to Codex as "qdash".',
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${mcpUrl}`),
        SECRET_RULES,
        `Merge this table into ~/.codex/config.toml:\n\n${fenced("toml", toml)}`,
        "The Codex app may not see variables exported only in a terminal. If I use the app, help me make them available to it without storing their values in config.toml.",
        MCP_VERIFY,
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
        'Add the QDash Remote MCP server to Claude Code as "qdash".',
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${connection.mcpUrl}`),
        SECRET_RULES,
        `Merge this entry into the project's .mcp.json:\n\n${json({
          mcpServers: {
            qdash: {
              type: "http",
              url: connection.mcpUrl,
              headers: headerReferences(connection, (name) => `\${${name}}`),
            },
          },
        })}`,
        "If you use `claude mcp add --transport http --scope project` instead, put each --header in single quotes so the shell does not replace ${QDASH_API_TOKEN} with its value.",
        MCP_VERIFY,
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
        'Add the QDash Remote MCP server to OpenCode as "qdash".',
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${connection.mcpUrl}`),
        SECRET_RULES,
        `Merge this entry into the project's opencode.json (or opencode.jsonc):\n\n${json({
          mcp: { servers: { qdash: server } },
        })}`,
        'This is the OpenCode V2 layout. Check the installed version first: V1 has no "servers" level, so there the "qdash" entry goes directly under "mcp".',
        MCP_VERIFY,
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
        'Add the QDash MCP server to Antigravity as "qdash".',
        connectionSection(connection, `MCP endpoint (Streamable HTTP): ${mcpUrl}`),
        SECRET_RULES,
        mode === "standard"
          ? `Remote option: only if this Antigravity version documents environment variables in MCP headers, add a "qdash" server to ${configPath} with "serverUrl" set to the endpoint above, and an Authorization header (Bearer, from QDASH_API_TOKEN)${
              connection.projectId ? " and an X-Project-Id header" : ""
            } under "headers". Otherwise the token would have to be stored in the file, so use the local stdio server instead:`
          : "Behind Cloudflare Access, use the local stdio server instead of the endpoint, so that no secret has to be stored in the MCP configuration:",
        stdioSteps(connection, configPath),
        MCP_VERIFY,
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
        'Add the local QDash MCP server (qdash-mcp, over stdio) to Claude Desktop as "qdash".',
        connectionSection(connection, `QDash API URL: ${connection.apiUrl}`),
        SECRET_RULES,
        stdioSteps(
          connection,
          "claude_desktop_config.json (on macOS, ~/Library/Application Support/Claude/claude_desktop_config.json)",
        ),
        MCP_VERIFY,
      ),
  },
] as const satisfies readonly McpAgent[];

export type McpAgentId = (typeof MCP_AGENTS)[number]["id"];
