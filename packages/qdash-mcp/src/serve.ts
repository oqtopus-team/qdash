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
import { feedbackByEnv } from "./feedback.ts";
import {
  isHttpUrl,
  isWebUrl,
  MAX_ENVIRONMENT_LENGTH,
  parseEnvironmentName,
} from "./instance-identity.ts";
import { parseListenArgs, type Environment } from "./listen-args.ts";
import { createQDashMcpHandler, isMcpRequestTarget } from "./server.ts";
import { telemetryByEnv } from "./telemetry.ts";
import { readOnlyByEnv } from "./write-mode.ts";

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
  QDASH_MCP_ACCESS_HOST  Dedicated Cloudflare Access hostname (assertions only, read-only)
  QDASH_WEB_URL        The QDash web UI, for links in tool results
  ENV                  The name of this QDash environment, such as staging, shown to clients
  QDASH_MCP_READ_ONLY  1 or true offers the read-only tools, plus qdash_give_feedback unless
                       QDASH_MCP_FEEDBACK=0
  QDASH_MCP_CODE_MODE  0 or false leaves out qdash_search and qdash_execute
  QDASH_MCP_FEEDBACK   0 or false leaves out qdash_give_feedback, the only write kept read-only
  QDASH_MCP_TELEMETRY  0 or false logs no JSON line per tool call and reports no calls to QDash's
                       usage counts
`;

export interface ServeConfig {
  readonly host: string;
  readonly port: number;
  readonly baseUrl: string;
  readonly webUrl?: string;
  readonly accessHost?: string;
  readonly environment?: string;
  readonly enableWrites: boolean;
  readonly enableCodeMode: boolean;
  readonly enableFeedback: boolean;
  readonly enableTelemetry: boolean;
}

export type ServeArgs =
  | { kind: "run"; config: ServeConfig }
  | { kind: "help" }
  | { kind: "error"; message: string };

/** The configuration of `qdash-mcp serve`: an option wins over its variable. */
export function parseServeArgs(argv: readonly string[], env: Environment): ServeArgs {
  const error = (message: string): ServeArgs => ({ kind: "error", message });
  const listenArgs = parseListenArgs(argv, env, {
    host: ["QDASH_MCP_HOST"],
    port: ["QDASH_MCP_PORT", "PORT"],
  });
  if (listenArgs.kind !== "run") return listenArgs;
  // The messages name the variable only: a value may hold a credential pasted by mistake.
  const baseUrl = env.QDASH_BASE_URL?.trim();
  if (!baseUrl) return error("QDASH_BASE_URL is required: set it to the QDash API's address");
  const accessHost = env.QDASH_MCP_ACCESS_HOST?.trim();
  if (accessHost && !/^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/.test(accessHost)) {
    return error("QDASH_MCP_ACCESS_HOST must be a hostname");
  }
  const webUrl = env.QDASH_WEB_URL?.trim();
  if (!isHttpUrl(baseUrl)) {
    return error("QDASH_BASE_URL must be an http:// or https:// URL without credentials");
  }
  if (webUrl && !isWebUrl(webUrl)) {
    return error(
      "QDASH_WEB_URL must be an http:// or https:// URL without credentials, a query, or a fragment",
    );
  }
  const { environment, invalid } = parseEnvironmentName(env.ENV);
  if (invalid) {
    return error(
      `ENV must be one line of at most ${MAX_ENVIRONMENT_LENGTH} characters without control characters`,
    );
  }
  return {
    kind: "run",
    config: {
      host: listenArgs.host ?? DEFAULT_SERVE_HOST,
      port: listenArgs.port ?? DEFAULT_SERVE_PORT,
      baseUrl,
      ...(accessHost ? { accessHost } : {}),
      ...(webUrl ? { webUrl } : {}),
      ...(environment ? { environment } : {}),
      enableWrites: !accessHost && !readOnlyByEnv(env),
      enableCodeMode: codeModeByEnv(env),
      enableFeedback: !accessHost && feedbackByEnv(env),
      enableTelemetry: !accessHost && telemetryByEnv(env),
    },
  };
}

export interface ServeOptions {
  readonly assets?: ServerAssets;
  readonly graceMs?: number;
  readonly log?: (message: string) => void;
  /** Where the JSON line of each tool call goes (default `log`). */
  readonly logEvent?: (line: string) => void;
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
    ...(config.environment ? { environment: config.environment } : {}),
    enableWrites: !config.accessHost && config.enableWrites,
    enableCodeMode: config.enableCodeMode,
    enableFeedback: !config.accessHost && config.enableFeedback,
    enableTelemetry: !config.accessHost && config.enableTelemetry,
    ...options.assets,
    log,
    ...(options.logEvent ? { logEvent: options.logEvent } : {}),
  });
  let stopping: Promise<void> | undefined;
  const server = createServer((req, res) => {
    if (config.accessHost && req.url !== "/health") {
      // The client bearer is opaque. Only the signed assertion belongs at the API,
      // which verifies the issuer, MCP audience and active account on each read.
      const path = /^\/mcp(?:\/([A-Za-z0-9][A-Za-z0-9._:-]{0,127}))?$/.exec(req.url ?? "");
      if (!path || req.headers.host !== config.accessHost) {
        res.writeHead(404).end();
        return;
      }
      const assertion = req.headers["cf-access-jwt-assertion"];
      if (
        typeof assertion !== "string" ||
        !/^[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+$/.test(assertion)
      ) {
        res.writeHead(401).end();
        return;
      }
      req.headers.authorization = `Bearer cfmcp.${assertion}`;
      delete req.headers["cf-access-jwt-assertion"];
      delete req.headers.cookie;
      delete req.headers["x-project-id"];
      if (path[1]) req.headers["x-project-id"] = path[1];
      req.url = "/mcp";
    }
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
    server = await startServer(config, {
      ...(io.assets ? { assets: io.assets } : {}),
      log,
      logEvent: (line) => io.diagnostics.writeEvent(line),
    });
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
      `Code Mode ${config.enableCodeMode ? "on" : "off"}, ` +
      `feedback ${config.enableFeedback ? "on" : "off"})`,
  );
  log(`[qdash-mcp] ${await signalled}: draining`);
  return Promise.race([server.shutdown().then(() => 0), again.then(() => 1)]);
}
