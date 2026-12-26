/**
 * `qdash-mcp serve`: the remote MCP endpoint (server.ts) as an HTTP server of its own, without
 * the Agent Runtime. `qdash server start` runs it on a loopback port behind its Caddy.
 *
 * `/mcp` is the endpoint, `/health` answers 200, or 503 while the server drains, and every
 * other path is 404. Each MCP request carries its caller's own QDash bearer token; the server
 * holds no credential of its own and never logs a token.
 */
import { createServer, type Server } from "node:http";
import { type AddressInfo, isIP, type Socket } from "node:net";

import type { ServerAssets } from "./assets.ts";
import { codeModeByEnv } from "./code-mode.ts";
import type { StdioDiagnostics } from "./diagnostics.ts";
import { createQDashMcpHandler, isMcpRequestTarget } from "./server.ts";
import { readOnlyByEnv } from "./write-mode.ts";

type Environment = Readonly<Record<string, string | undefined>>;

export const DEFAULT_SERVE_HOST = "127.0.0.1";
export const DEFAULT_SERVE_PORT = 8003;
/** How long a shutdown waits for running requests before it ends them. */
export const DEFAULT_SERVE_GRACE_MS = 5_000;
const DRAIN_POLL_MS = 50;
/** How long a shutdown waits for the closed server to say so. */
const CLOSE_TIMEOUT_MS = 1_000;

export const SERVE_USAGE = `Usage: qdash-mcp serve [--host <host>] [--port <port>]

Serve QDash's MCP tools and skills over Streamable HTTP at /mcp, with a health check at
/health. Each request carries the caller's own QDash bearer token.

  --host <host>  Interface to bind (default: QDASH_MCP_HOST, else ${DEFAULT_SERVE_HOST})
  --port <port>  Port to bind; 0 picks a free one (default: QDASH_MCP_PORT, else PORT, else
                 ${DEFAULT_SERVE_PORT})
  --help         Show this help

Environment:
  QDASH_BASE_URL       The QDash API, such as http://127.0.0.1:5714/api (required)
  QDASH_WEB_URL        The QDash web UI, for links in tool results
  QDASH_MCP_READ_ONLY  1 or true offers the read-only tools only
  QDASH_MCP_CODE_MODE  0 or false leaves out qdash_search and qdash_execute
`;

export interface ServeConfig {
  readonly host: string;
  readonly port: number;
  readonly baseUrl: string;
  readonly webUrl?: string;
  readonly enableWrites: boolean;
  readonly enableCodeMode: boolean;
}

export type ServeArgs =
  | { kind: "run"; config: ServeConfig }
  | { kind: "help" }
  | { kind: "error"; message: string };

/** The non-blank value of the first of `names` that `env` sets, with its name. */
function firstSet(env: Environment, names: readonly string[]): [string, string] | undefined {
  for (const name of names) {
    const value = env[name]?.trim();
    if (value) return [name, value];
  }
  return undefined;
}

/** Whether `value` is an http(s) URL without credentials, which fetch would refuse. */
function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return /^https?:$/.test(url.protocol) && url.username === "" && url.password === "";
  } catch {
    return false;
  }
}

/** Whether `value` is an IP address or a host name, and so no URL pasted by mistake. */
function isHost(value: string): boolean {
  return isIP(value) !== 0 || /^[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$/.test(value);
}

/** The configuration of `qdash-mcp serve`: an option wins over its variable. */
export function parseServeArgs(argv: readonly string[], env: Environment): ServeArgs {
  const error = (message: string): ServeArgs => ({ kind: "error", message });
  const given = new Map<string, string>();
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index] ?? "";
    const equals = arg.startsWith("--") ? arg.indexOf("=") : -1;
    const flag = equals === -1 ? arg : arg.slice(0, equals);
    if (flag === "--help" || flag === "-h") return { kind: "help" };
    if (flag !== "--host" && flag !== "--port") {
      // Only the name of an option is repeated: anything else may be a pasted credential.
      return error(
        /^--?[a-z][a-z-]*$/i.test(flag) ? `unknown option: ${flag}` : "unexpected argument",
      );
    }
    if (given.has(flag)) return error(`${flag} is given more than once`);
    const value = equals === -1 ? argv[(index += 1)] : arg.slice(equals + 1);
    if (!value || (equals === -1 && value.startsWith("--"))) return error(`${flag} needs a value`);
    given.set(flag, value);
  }
  const option = (flag: string): [string, string] | undefined => {
    const value = given.get(flag);
    return value === undefined ? undefined : [flag, value];
  };
  const host = option("--host") ?? firstSet(env, ["QDASH_MCP_HOST"]);
  if (host && !isHost(host[1])) {
    return error(`${host[0]} must be an IP address or a host name, without a scheme or port`);
  }
  const port = option("--port") ?? firstSet(env, ["QDASH_MCP_PORT", "PORT"]);
  if (port && !(/^\d{1,5}$/.test(port[1]) && Number(port[1]) < 65536)) {
    return error(`${port[0]} must be a port between 0 and 65535`);
  }
  // The messages name the variable only: a value may hold a credential pasted by mistake.
  const baseUrl = env.QDASH_BASE_URL?.trim();
  if (!baseUrl) return error("QDASH_BASE_URL is required: set it to the QDash API's address");
  const webUrl = env.QDASH_WEB_URL?.trim();
  for (const [name, value] of [
    ["QDASH_BASE_URL", baseUrl],
    ["QDASH_WEB_URL", webUrl],
  ]) {
    if (value && !isHttpUrl(value)) {
      return error(`${name} must be an http:// or https:// URL without credentials`);
    }
  }
  return {
    kind: "run",
    config: {
      host: host?.[1] ?? DEFAULT_SERVE_HOST,
      port: port ? Number(port[1]) : DEFAULT_SERVE_PORT,
      baseUrl,
      ...(webUrl ? { webUrl } : {}),
      enableWrites: !readOnlyByEnv(env),
      enableCodeMode: codeModeByEnv(env),
    },
  };
}

export interface ServeOptions {
  readonly assets?: ServerAssets;
  readonly graceMs?: number;
  readonly log?: (message: string) => void;
}

export interface RunningServer {
  /** Where the server listens, such as `http://127.0.0.1:8003`. */
  readonly url: string;
  /**
   * Drain and stop: refuse new work, wait for the running requests up to the grace period,
   * then end every session and connection. Later calls return the first call's promise.
   */
  shutdown(): Promise<void>;
}

function listen(server: Server, host: string, port: number): Promise<AddressInfo> {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, () => {
      server.off("error", reject);
      resolve(server.address() as AddressInfo);
    });
  });
}

/** Start serving `config`; rejects when the address cannot be bound. */
export async function startServer(
  config: ServeConfig,
  options: ServeOptions = {},
): Promise<RunningServer> {
  const log = options.log ?? (() => undefined);
  const graceMs = options.graceMs ?? DEFAULT_SERVE_GRACE_MS;
  const mcp = createQDashMcpHandler({
    baseUrl: config.baseUrl,
    ...(config.webUrl ? { webUrl: config.webUrl } : {}),
    enableWrites: config.enableWrites,
    enableCodeMode: config.enableCodeMode,
    ...options.assets,
    log,
  });
  let stopping: Promise<void> | undefined;
  const server = createServer((req, res) => {
    if (isMcpRequestTarget(req.url)) {
      void mcp.handle(req, res);
      return;
    }
    if (req.method === "GET" && req.url === "/health") {
      res.writeHead(stopping ? 503 : 200, {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
      });
      res.end(JSON.stringify({ status: stopping ? "draining" : "ok" }));
      return;
    }
    res.writeHead(404).end();
  });
  const sockets = new Set<Socket>();
  server.on("connection", (socket) => {
    sockets.add(socket);
    socket.once("close", () => sockets.delete(socket));
  });
  let address: AddressInfo;
  try {
    address = await listen(server, config.host, config.port);
  } catch (cause) {
    await mcp.close();
    throw cause;
  }

  async function stop(): Promise<void> {
    // Still listening: a running call may wait for its user's approval, which arrives in a
    // POST of its own, and /health tells a proxy to stop sending. New work is refused.
    mcp.drain();
    const deadline = Date.now() + graceMs;
    while (mcp.active > 0 && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, DRAIN_POLL_MS));
    }
    if (mcp.active > 0) log(`[qdash-mcp] ending ${mcp.active} request(s) still running`);
    // Sessions hold open streams; end them before the connections close.
    await mcp.close();
    // Before close(): after it, Bun's closeAllConnections() does nothing, and a connection
    // still open holds the callback of close() back.
    server.closeAllConnections();
    await new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        log("[qdash-mcp] the server did not confirm that it closed");
        resolve();
      }, CLOSE_TIMEOUT_MS);
      server.close(() => {
        clearTimeout(timer);
        resolve();
      });
      for (const socket of sockets) socket.destroy();
    });
  }

  const host = address.family === "IPv6" ? `[${address.address}]` : address.address;
  return {
    url: `http://${host}:${address.port}`,
    shutdown: () => (stopping ??= stop()),
  };
}

export interface ServeIo {
  readonly env: Environment;
  /** Where usage, errors, and logs are written, scrubbed. */
  readonly diagnostics: StdioDiagnostics;
  readonly assets?: ServerAssets;
}

/**
 * Run `qdash-mcp serve` with `argv` until SIGINT or SIGTERM. Returns the exit code: 0 after a
 * graceful stop or `--help`, 2 for a usage or configuration error, 1 when the address cannot be
 * bound or a second signal cuts the drain short.
 */
export async function runServe(argv: readonly string[], io: ServeIo): Promise<number> {
  const log = (message: string) => io.diagnostics.write(`${message}\n`);
  const args = parseServeArgs(argv, io.env);
  if (args.kind === "help") {
    io.diagnostics.write(SERVE_USAGE);
    return 0;
  }
  if (args.kind === "error") {
    log(`qdash-mcp serve: ${args.message}`);
    log("Run qdash-mcp serve --help for usage.");
    return 2;
  }
  const { config } = args;
  // Installed before the server answers, so a signal right after the start is not lost.
  let onSignal: (signal: NodeJS.Signals) => void = () => undefined;
  const signalled = new Promise<NodeJS.Signals>((resolve) => {
    onSignal = resolve;
  });
  const again = new Promise<void>((resolve) => {
    let count = 0;
    for (const signal of ["SIGINT", "SIGTERM"] as const) {
      process.on(signal, () => {
        count += 1;
        if (count === 1) onSignal(signal);
        else resolve();
      });
    }
  });
  let server: RunningServer;
  try {
    server = await startServer(config, { ...(io.assets ? { assets: io.assets } : {}), log });
  } catch (cause) {
    const reason = (cause as NodeJS.ErrnoException).code ?? (cause as Error).name;
    // A host name may still be a secret pasted into the wrong variable; an address is not.
    const host = isIP(config.host) ? config.host : "the given host";
    log(`qdash-mcp serve: cannot listen on ${host} port ${config.port} (${reason})`);
    return 1;
  }
  log(
    `[qdash-mcp] listening on ${server.url} (/mcp: ` +
      `${config.enableWrites ? "writes with elicitation approval" : "read-only"}, ` +
      `Code Mode ${config.enableCodeMode ? "on" : "off"})`,
  );
  log(`[qdash-mcp] ${await signalled}: draining`);
  return Promise.race([server.shutdown().then(() => 0), again.then(() => 1)]);
}
