/**
 * The local MCP server over stdio: the same read-only, fail-closed tools and skill resources
 * as the remote endpoint, connected with the user's own QDash client configuration. The
 * connection is chosen once, at startup, by the command line: a profile of
 * `~/.config/qdash/config.toml` (else the legacy `config.ini`), another config file, or the
 * `QDASH_*` environment, with pi-qdash's rules for each (Cloudflare Access service tokens and
 * `api_token_env` included). Tool calls cannot change it: their `profile`, `configPath`, and
 * `useEnv` are removed as on the remote endpoint.
 *
 * Standard output carries MCP JSON-RPC frames only; usage, errors, and logs go to standard
 * error. Everything printed or returned has the credentials of the environment and the
 * selected profile replaced, and the bearer tokens the session signs in with as well.
 */
import type { Readable, Writable } from "node:stream";

import type { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { QDash, QDashConfigError } from "@oqtopus-team/qdash-sdk";
import {
  connectionConfig,
  connectionSource,
  type ConnectionParams,
} from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection.ts";
import { configSecrets } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-secrets.ts";
import { errorText } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";

import type { ServerAssets } from "./assets.ts";
import { scrubSecrets } from "./auth.ts";
import { cancellableFetch } from "./connection.ts";
import { environmentSecrets, secretTrackingFetch, StdioDiagnostics } from "./diagnostics.ts";
import { codeModeByEnv, type CodeModeOptions } from "./code-mode.ts";
import { feedbackByEnv } from "./feedback.ts";
import { createQDashMcpServer } from "./mcp-server.ts";
import { loadSkillResources, type SkillResources } from "./resources.ts";
import { telemetryByEnv } from "./telemetry.ts";
import { remoteToolCatalog } from "./tools.ts";
import { createUsageReporter, type UsageReporter } from "./usage.ts";
import { readOnlyByEnv } from "./write-mode.ts";

export { configSecrets };

type Environment = Readonly<Record<string, string | undefined>>;

export const STDIO_USAGE = `Usage: qdash-mcp [--profile <name>] [--config <path>] [--use-env] [--read-only] [--no-code-mode]
       qdash-mcp serve [--host <host>] [--port <port>]
       qdash-mcp --version

Serve QDash's MCP tools and skills over stdio, connected with your QDash client
configuration. Each reviewed write runs only after you approve it in your MCP client
(form elicitation); a client without elicitation cannot run one.

  --profile <name>  Profile of the config file (default: its default_profile, else "default")
  --config <path>   Config file: a .toml file shared with the QDash SDKs, or a legacy INI
                    config.ini (default: ~/.config/qdash/config.toml, else config.ini)
  --use-env         Connect with the QDASH_* environment variables instead of a config file
  --read-only       Offer the read-only tools (also QDASH_MCP_READ_ONLY=1 or true), plus
                    qdash_give_feedback unless QDASH_MCP_FEEDBACK=0
  --no-code-mode    Leave out qdash_search and qdash_execute, which run read-only analysis
                    scripts in a sandbox (also QDASH_MCP_CODE_MODE=0 or false)
  --help            Show this help

qdash-mcp serve runs the Streamable HTTP server instead; see qdash-mcp serve --help.

QDASH_MCP_FEEDBACK=0 or false leaves out qdash_give_feedback, which reports problems with QDash
itself as Forum threads and is the only write --read-only keeps.

QDASH_MCP_TELEMETRY=0 or false logs no JSON line per tool call to standard error, and reports no
calls to QDash's usage counts.

Without options, QDASH_BASE_URL in the environment selects the environment; otherwise the
default config file and profile are used.
`;

export type StdioArgs =
  | { kind: "run"; params: ConnectionParams; readOnly: boolean; noCodeMode: boolean }
  | { kind: "help" }
  | { kind: "error"; message: string };

/** The command line of `qdash-mcp`; an unknown, repeated, or conflicting option is an error. */
export function parseStdioArgs(argv: readonly string[]): StdioArgs {
  const params: { profile?: string; configPath?: string; useEnv?: boolean } = {};
  const seen = new Set<string>();
  let readOnly = false;
  let noCodeMode = false;
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index] ?? "";
    const equals = arg.startsWith("--") ? arg.indexOf("=") : -1;
    const flag = equals === -1 ? arg : arg.slice(0, equals);
    const inline = equals === -1 ? undefined : arg.slice(equals + 1);
    if (flag === "--help" || flag === "-h") return { kind: "help" };
    if (
      flag !== "--profile" &&
      flag !== "--config" &&
      flag !== "--use-env" &&
      flag !== "--read-only" &&
      flag !== "--no-code-mode"
    ) {
      return { kind: "error", message: `unknown option: ${flag}` };
    }
    if (seen.has(flag)) return { kind: "error", message: `${flag} is given more than once` };
    seen.add(flag);
    if (flag === "--read-only") {
      if (inline !== undefined) return { kind: "error", message: "--read-only takes no value" };
      readOnly = true;
      continue;
    }
    if (flag === "--no-code-mode") {
      if (inline !== undefined) return { kind: "error", message: "--no-code-mode takes no value" };
      noCodeMode = true;
      continue;
    }
    if (flag === "--use-env") {
      if (inline !== undefined) return { kind: "error", message: "--use-env takes no value" };
      params.useEnv = true;
      continue;
    }
    const value = inline ?? argv[index + 1];
    if (inline === undefined) index += 1;
    if (value === undefined || value === "" || (inline === undefined && value.startsWith("--"))) {
      return { kind: "error", message: `${flag} needs a value` };
    }
    if (flag === "--profile") params.profile = value;
    else params.configPath = value;
  }
  if (params.useEnv && (params.profile !== undefined || params.configPath !== undefined)) {
    return { kind: "error", message: "--use-env cannot be combined with --profile or --config" };
  }
  // An explicit file or profile is used even when QDASH_BASE_URL is set.
  if (!params.useEnv && (params.profile !== undefined || params.configPath !== undefined)) {
    params.useEnv = false;
  }
  return { kind: "run", params, readOnly, noCodeMode };
}

/** The QDash connection a stdio server uses, and the values that must never be printed. */
export interface LocalQDash {
  /** `signal`, when given, cancels every request of the connection, its sign-in included. */
  connect(signal?: AbortSignal): Promise<QDashConnection>;
  /**
   * The values output must never show: the selected profile's token, Cloudflare Access secret,
   * and password, the environment's credentials, and every bearer token the connection has
   * sent or been issued so far. It grows while the server runs; read it at each use.
   */
  readonly secrets: ReadonlySet<string>;
  /** Where it connects, such as `profile:staging` or `env`; no values. */
  readonly source: string;
  readonly webUrl?: string;
}

/**
 * Resolve the connection of `params` with pi-qdash's loader, as pi CLI would. `fetch` is for
 * tests and custom transports; the built-in one is used otherwise. Either way, requests go
 * through a wrapper that records the bearer tokens they carry in `secrets`.
 */
export async function resolveLocalQDash(
  params: ConnectionParams,
  env: Environment = process.env,
  options: { fetch?: typeof fetch } = {},
): Promise<LocalQDash> {
  const config = await connectionConfig(params, env);
  try {
    new URL(config.baseUrl);
  } catch (cause) {
    throw new QDashConfigError("baseUrl must be a valid URL", { cause });
  }
  // The SDK refuses these without a custom fetch that applies them; the tracking wrapper below
  // is a custom fetch to the SDK but applies neither, so the refusal is made here instead.
  if (!options.fetch && (config.proxy || !config.verifyTls)) {
    throw new QDashConfigError(
      "proxy and verifyTls=false need a custom fetch that applies them; qdash-mcp uses the " +
        "built-in fetch, which cannot, and does not ignore them.",
    );
  }
  const secrets = new Set([...configSecrets(config, env), ...environmentSecrets(env)]);
  const base: typeof fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  const tracked = secretTrackingFetch(base, secrets);
  const webUrl = env.QDASH_WEB_URL?.trim();
  return {
    // A connection built from the resolved config: inside the tools' connection scope,
    // pi-qdash's own loader returns the scope's connection, so it cannot be called here.
    connect: async (signal) => {
      const fetch = signal ? cancellableFetch(tracked, signal) : tracked;
      return new QDashConnection(new QDash(config, { env, fetch }), secrets);
    },
    secrets,
    source: connectionSource(params, env),
    ...(webUrl ? { webUrl } : {}),
  };
}

/** A QDash MCP server for `local`; connect it to stdio or to any other MCP transport. */
export function createQDashStdioServer(
  local: LocalQDash,
  options: {
    skillsDir?: string;
    /** Skills already indexed; wins over `skillsDir`. */
    skills?: SkillResources;
    log?: (message: string) => void;
    /** Where the JSON line of each tool call goes, unscrubbed as it needs to be (default `log`). */
    logEvent?: (line: string) => void;
    /** Replaces secrets in responses and logs; defaults to removing `local.secrets`. */
    scrub?: (text: string) => string;
    /** Offer writes, each reviewed write approved through elicitation (default true). */
    enableWrites?: boolean;
    /** Offer Code Mode's `qdash_search` and `qdash_execute` (default true). */
    enableCodeMode?: boolean;
    /** Offer `qdash_give_feedback` (default true), read-only as well. */
    enableFeedback?: boolean;
    /** Log a JSON line per tool call and add recent calls to feedback (default true). */
    enableTelemetry?: boolean;
    /** Where tool calls are reported for QDash's usage counts (default: nowhere). */
    usage?: Pick<UsageReporter, "record">;
    /** Code Mode's limits and sandbox loader; read only with `enableCodeMode`. */
    codeMode?: CodeModeOptions;
    /** How often a wait reports that it still waits (default 15 s). */
    waitProgressMs?: number;
    /** How long the user has to answer an approval (default 10 minutes). */
    approvalTimeoutMs?: number;
  } = {},
): McpServer {
  const scrub = options.scrub ?? ((text: string) => scrubSecrets(text, local.secrets));
  const log = options.log ?? (() => undefined);
  const catalog = remoteToolCatalog(undefined, {
    enableWrites: options.enableWrites !== false,
    enableCodeMode: options.enableCodeMode !== false,
    enableFeedback: options.enableFeedback !== false,
    ...(options.codeMode ? { codeMode: options.codeMode } : {}),
  });
  return createQDashMcpServer(catalog, options.skills ?? loadSkillResources(options.skillsDir), {
    connect: local.connect,
    scrub,
    ...(local.webUrl ? { webUrl: local.webUrl } : {}),
    log: (message) => log(scrub(message)),
    logEvent: options.logEvent ?? log,
    enableTelemetry: options.enableTelemetry !== false,
    ...(options.usage ? { usage: options.usage } : {}),
    ...(options.waitProgressMs ? { waitProgressMs: options.waitProgressMs } : {}),
    ...(options.approvalTimeoutMs ? { approvalTimeoutMs: options.approvalTimeoutMs } : {}),
  });
}

export interface StdioIo {
  env: Environment;
  stdin: Readable;
  stdout: Writable;
  stderr: Writable;
  /** For tests: the fetch QDash requests go through. */
  fetch?: typeof fetch;
  /**
   * Where usage, errors, and logs are written, scrubbed. The CLI passes the one its console
   * is redirected to, so it learns the profile's secrets too; one on `stderr` otherwise.
   */
  diagnostics?: StdioDiagnostics;
  /** What a compiled binary embeds; read from the installed packages otherwise. */
  assets?: ServerAssets;
}

/**
 * Run `qdash-mcp` with `argv` until the client closes standard input. Returns the exit code:
 * 0 after a normal end or `--help`, 2 for a usage error, 1 when the configuration cannot be
 * used.
 */
export async function runStdio(argv: readonly string[], io: StdioIo): Promise<number> {
  const diagnostics = io.diagnostics ?? new StdioDiagnostics(io.stderr, io.env);
  const error = (message: string) => diagnostics.write(`qdash-mcp: ${message}\n`);
  const args = parseStdioArgs(argv);
  if (args.kind === "help") {
    diagnostics.write(STDIO_USAGE);
    return 0;
  }
  if (args.kind === "error") {
    error(args.message);
    diagnostics.write("Run qdash-mcp --help for usage.\n");
    return 2;
  }
  let local: LocalQDash;
  try {
    local = await resolveLocalQDash(args.params, io.env, io.fetch ? { fetch: io.fetch } : {});
  } catch (cause) {
    // pi-qdash's loader names files, profiles, and fields in its messages, not values; the
    // environment's credentials are scrubbed in case a parser quotes one anyway.
    error(errorText(cause));
    return 1;
  }
  diagnostics.watch(local.secrets);
  const enableWrites = !(args.readOnly || readOnlyByEnv(io.env));
  const enableCodeMode = !args.noCodeMode && codeModeByEnv(io.env);
  const enableTelemetry = telemetryByEnv(io.env);
  const usage = enableTelemetry ? createUsageReporter({ connect: local.connect }) : undefined;
  const server = createQDashStdioServer(local, {
    scrub: (text) => diagnostics.scrub(text),
    log: (message) => diagnostics.write(`${message}\n`),
    logEvent: (line) => diagnostics.writeEvent(line),
    enableWrites,
    enableCodeMode,
    enableFeedback: feedbackByEnv(io.env),
    enableTelemetry,
    ...(usage ? { usage } : {}),
    ...io.assets,
  });
  const transport = new StdioServerTransport(io.stdin, io.stdout);
  const closed = new Promise<void>((resolve) => {
    server.server.onclose = () => resolve();
  });
  // Without this, a client that closes stdin would leave the server waiting.
  io.stdin.once("end", () => void server.close());
  transport.onerror = (cause) => error(`transport error: ${cause.name}`);
  await server.connect(transport);
  error(
    enableWrites
      ? `serving QDash tools with writes over stdio (${local.source}); each reviewed write asks for approval`
      : `serving QDash read-only tools over stdio (${local.source})`,
  );
  error(
    enableCodeMode
      ? "Code Mode on: qdash_search and qdash_execute run read-only scripts in a sandbox"
      : "Code Mode off (--no-code-mode or QDASH_MCP_CODE_MODE=0)",
  );
  await closed;
  await usage?.close();
  return 0;
}
