/** The command line of the runtime's server, from source (server.ts) or compiled (binary.ts). */
import { parseListenArgs } from "@oqtopus-team/qdash-mcp";

export const DEFAULT_PORT = 8002;

/** What `--version` prints: the QDash release of a compiled binary, else `dev`. */
export const AGENT_RUNTIME_VERSION: string =
  typeof QDASH_AGENT_RUNTIME_BUILD_VERSION === "string" ? QDASH_AGENT_RUNTIME_BUILD_VERSION : "dev";

export const USAGE = `Usage: qdash-agent-runtime [--host <host>] [--port <port>]

Serve QDash's AI Agent to the QDash API, with a health check at /health and, when
QDASH_BASE_URL is set, QDash's MCP tools at /mcp.

  --host <host>  Interface to bind (default: AGENT_RUNTIME_HOST, else every interface)
  --port <port>  Port to bind; 0 picks a free one (default: PORT, else ${DEFAULT_PORT})
  --version      Print the version
  --help         Show this help

Environment:
  QDASH_BASE_URL            The QDash API the Agent's tools call
  QDASH_WEB_URL             The QDash web UI, for links in answers
  ENV                       The name of this QDash environment, shown to MCP clients
  QDASH_CONFIG_DIR          Configuration tree with agent/ (default: /app/config)
  QDASH_CONFIG_OVERRIDE_DIR Site overrides merged over it
  AGENT_RUNTIME_TOKEN_FILE  Secret shared with the API; created when missing
  AGENT_STATE_DIR           Conversations (default: /app/state)
  PI_CODING_AGENT_DIR       Generated model catalog (default: /app/.pi-agent)
  AGENT_WORK_DIR            Working directory (default: /app/workspace)
`;

/** Where the server listens; without a host, on every interface. */
export interface ListenAddress {
  readonly host?: string;
  readonly port: number;
}

export type ServerCommand =
  | { kind: "run"; address: ListenAddress }
  | { kind: "print"; text: string }
  | { kind: "error"; message: string };

/** Read the command line `argv`: an option wins over its variable. */
export function parseServerCommand(
  argv: readonly string[],
  env: Readonly<Record<string, string | undefined>>,
): ServerCommand {
  if (argv.length === 1 && argv[0] === "--version") {
    return { kind: "print", text: `${AGENT_RUNTIME_VERSION}\n` };
  }
  const args = parseListenArgs(argv, env, { host: ["AGENT_RUNTIME_HOST"], port: ["PORT"] });
  if (args.kind === "help") return { kind: "print", text: USAGE };
  if (args.kind === "error") return args;
  return {
    kind: "run",
    address: { ...(args.host ? { host: args.host } : {}), port: args.port ?? DEFAULT_PORT },
  };
}

/** The address `argv` asks for; `--version`, `--help`, and a refused option end the process. */
export function listenAddressOrExit(argv: readonly string[]): ListenAddress {
  const command = parseServerCommand(argv, process.env);
  if (command.kind === "run") return command.address;
  if (command.kind === "print") {
    process.stdout.write(command.text);
    process.exit(0);
  }
  process.stderr.write(
    `qdash-agent-runtime: ${command.message}\nRun qdash-agent-runtime --help for usage.\n`,
  );
  process.exit(2);
}
