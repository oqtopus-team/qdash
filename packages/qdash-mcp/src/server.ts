/**
 * The remote MCP endpoint over Streamable HTTP. Every request carries the caller's QDash bearer
 * token and is checked against QDash; its tools connect as that caller only.
 *
 * By default the endpoint offers writes and keeps sessions (`Mcp-Session-Id`, sessions.ts),
 * because a reviewed write must ask its user through elicitation and a wait reports progress
 * while the call runs. Each session belongs to the token and project that created it; GET
 * opens its stream and DELETE ends it.
 *
 * Read-only (`enableWrites: false`), the endpoint is stateless: each POST is answered by its
 * own MCP server instance, so no state, token, or project is shared between requests, and GET
 * and DELETE are answered 405, as the transport specification allows. Feedback is then limited
 * by QDash alone: an instance answers one request, so it never reaches its own limit, knows neither
 * the client's name nor its earlier calls, and adds none of them to a report or a log line. Its
 * usage report (usage.ts) is sent once the response is.
 */
import { randomUUID } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";

import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";

import {
  callerFromHeaders,
  SessionCredential,
  withoutSecret,
  wwwAuthenticate,
  type AuthFailure,
  type RemoteCaller,
} from "./auth.ts";
import {
  callerConnection,
  currentTokenFetch,
  verifyCaller,
  type QDashUpstream,
} from "./connection.ts";
import { admittedWhileDraining, readJsonBody } from "./draining.ts";
import type { CodeModeOptions } from "./code-mode.ts";
import { MAX_ENVIRONMENT_LENGTH, parseEnvironmentName } from "./instance-identity.ts";
import { verifiedAuth } from "./invocation.ts";
import { ExecutionEvents, type EventConfig } from "./execution-events.ts";
import { createQDashMcpServer } from "./mcp-server.ts";
import { loadSkillResources, type SkillResources } from "./resources.ts";
import { McpSessionStore, type McpSession } from "./sessions.ts";
import { remoteToolCatalog } from "./tools.ts";
import { createUsageReporter } from "./usage.ts";

export const MCP_PATH = "/mcp";
const DEFAULT_MAX_BODY_BYTES = 4 * 1024 * 1024;

export interface QDashMcpOptions extends QDashUpstream {
  readonly executionEvents?: EventConfig;
  /** Skill documents to offer as resources (default: pi-qdash's skills directory). */
  readonly skillsDir?: string;
  /** Skills already indexed, such as those a compiled binary embeds; wins over `skillsDir`. */
  readonly skills?: SkillResources;
  /**
   * Browser origins allowed to call the endpoint. A request with any other `Origin` header is
   * refused (DNS rebinding protection); requests without one, as MCP clients send, pass.
   */
  readonly allowedOrigins?: readonly string[];
  /**
   * The QDash web UI address for links in tool results, from the server's own configuration
   * (never a request); without it, links derive from `baseUrl`. An address that is not an
   * http(s) URL, or has credentials, a query, or a fragment, counts as none.
   */
  readonly webUrl?: string;
  /**
   * The name of this QDash environment, such as `staging`, which tells a client's QDash servers
   * apart. From the server's own configuration, like `webUrl`; one line of at most 128
   * characters, or the handler is not created.
   */
  readonly environment?: string;
  /** Check each request's token, and its project when named, with QDash (default true). */
  readonly verifyCaller?: boolean;
  /** Largest request body read, in bytes (default 4 MiB). */
  readonly maxRequestBodyBytes?: number;
  /** Where request outcomes are logged; never with a token, header, or argument. */
  readonly log?: (message: string) => void;
  /** Where the JSON line of each tool call goes (default `log`). */
  readonly logEvent?: (line: string) => void;
  /**
   * Offer writes, each reviewed write approved by its user through elicitation, over
   * sessions (default true). False serves the read-only tools, stateless.
   */
  readonly enableWrites?: boolean;
  /**
   * Offer Code Mode's `qdash_search` and `qdash_execute` next to the dedicated tools. On by
   * default here and in the Agent Runtime, which passes false only when `QDASH_MCP_CODE_MODE`
   * is `0` or `false` (any case).
   */
  readonly enableCodeMode?: boolean;
  /** Offer `qdash_give_feedback` (default true), read-only as well (feedback.ts). */
  readonly enableFeedback?: boolean;
  /**
   * Log a JSON line per tool call and count the calls in the caller's project (default true);
   * telemetry.ts says what a line holds, usage.ts what QDash gets.
   */
  readonly enableTelemetry?: boolean;
  /** How long a session's calls are collected before QDash counts them (default 10 s). */
  readonly usageReportIntervalMs?: number;
  /** Code Mode's limits and sandbox loader (code-mode.ts); read only with `enableCodeMode`. */
  readonly codeMode?: CodeModeOptions;
  /** Most sessions open at once with writes enabled (default 64). */
  readonly maxSessions?: number;
  /** A session with no request for this long is closed (default 30 minutes). */
  readonly sessionIdleTtlMs?: number;
  /** How often a wait reports that it still waits (default 15 s). */
  readonly waitProgressMs?: number;
  /** How long a user has to answer an approval before the write is refused (default 10 min). */
  readonly approvalTimeoutMs?: number;
}

export interface QDashMcpHandler {
  /** Answer one request to the MCP endpoint (any method). */
  handle(req: IncomingMessage, res: ServerResponse): Promise<void>;
  /**
   * Requests being answered, for a graceful shutdown to wait on. A session's open GET stream
   * only carries notifications and is not counted.
   */
  readonly active: number;
  /** Sessions open (always 0 read-only). */
  readonly sessions: number;
  /**
   * Start no new work, for a shutdown: from now on only a session's answers to its running
   * calls (an approval, a cancellation) and its DELETE are admitted (draining.ts).
   */
  drain(): void;
  /**
   * End every session and stop the idle sweep, for a shutdown. Waits a second at most for the
   * last usage reports.
   */
  close(): Promise<void>;
}

const SESSION_HEADER = "mcp-session-id";

/** Whether `url` (a request target) names the MCP endpoint; a query string is allowed. */
export function isMcpRequestTarget(url: string | undefined): boolean {
  if (!url) return false;
  const path = url.split("?", 1)[0];
  return path === MCP_PATH;
}

function sendJson(
  res: ServerResponse,
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
): void {
  if (res.headersSent) {
    if (!res.writableEnded) res.end();
    return;
  }
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Cache-Control": "no-store",
    ...headers,
  });
  res.end(JSON.stringify(body));
}

function sendAuthFailure(res: ServerResponse, failure: AuthFailure): void {
  sendJson(
    res,
    failure.status,
    { error: failure.error, error_description: failure.description },
    // RFC 6750 challenges only answer authentication (401) and authorization (403) failures.
    failure.status === 401 || failure.status === 403
      ? { "WWW-Authenticate": wwwAuthenticate(failure) }
      : {},
  );
}

/** A JSON-RPC error with no request ID, for failures before any message was read. */
function sendRpcError(
  res: ServerResponse,
  status: number,
  code: number,
  message: string,
  headers = {},
): void {
  sendJson(res, status, { jsonrpc: "2.0", error: { code, message }, id: null }, headers);
}

/** Build the handler of the MCP endpoint; the tools and skills are indexed once, here. */
export function createQDashMcpHandler(options: QDashMcpOptions): QDashMcpHandler {
  return createHandler(options, false, eventService(options));
}

function eventService(options: QDashMcpOptions) {
  return options.executionEvents && options.verifyCaller !== false
    ? new ExecutionEvents(options.executionEvents, options)
    : undefined;
}

function createHandler(
  options: QDashMcpOptions,
  delegated: boolean,
  events?: ExecutionEvents,
): QDashMcpHandler {
  const upstream: QDashUpstream = {
    baseUrl: new URL(options.baseUrl).href.replace(/\/+$/, ""),
    ...(options.fetch ? { fetch: options.fetch } : {}),
  };
  const enableWrites = options.enableWrites !== false;
  const catalog = remoteToolCatalog(undefined, {
    enableWrites,
    enableCodeMode: options.enableCodeMode !== false,
    enableFeedback: options.enableFeedback !== false,
    ...(options.codeMode ? { codeMode: options.codeMode } : {}),
  });
  const skills = options.skills ?? loadSkillResources(options.skillsDir);
  const allowedOrigins = new Set(options.allowedOrigins ?? []);
  const verify = options.verifyCaller ?? true;
  const webUrl = options.webUrl?.trim() || undefined;
  const { environment, invalid } = parseEnvironmentName(options.environment);
  if (invalid) {
    throw new TypeError(
      `environment must be one line of at most ${MAX_ENVIRONMENT_LENGTH} characters without control characters`,
    );
  }
  if (!delegated) events?.start();
  const maxBody = options.maxRequestBodyBytes ?? DEFAULT_MAX_BODY_BYTES;
  const log = options.log ?? ((message: string) => console.log(message));
  let active = 0;
  let draining = false;
  const store = new McpSessionStore({
    ...(options.maxSessions !== undefined ? { maxSessions: options.maxSessions } : {}),
    ...(options.sessionIdleTtlMs !== undefined ? { idleTtlMs: options.sessionIdleTtlMs } : {}),
  });
  const sweeper = enableWrites
    ? setInterval(() => store.sweep(), Math.min(store.idleTtlMs, 60_000))
    : undefined;
  sweeper?.unref?.();
  /** The last usage reports of closed servers, still on their way. */
  const lastReports = new Set<Promise<void>>();

  /** An MCP server acting as `caller`; call `endReports` once it is closed. */
  function serverFor(caller: RemoteCaller) {
    // A signed Access assertion can rotate between requests, including during elicitation.
    // Never use the initialize request's assertion as a long-lived credential.
    const credential = delegated ? new SessionCredential(caller) : undefined;
    const base = upstream.fetch ?? ((input, init) => globalThis.fetch(input, init));
    const connect = callerConnection(
      credential
        ? { ...upstream, fetch: currentTokenFetch(base, () => credential.token) }
        : upstream,
      caller,
    );
    const usage =
      options.enableTelemetry !== false
        ? createUsageReporter({
            connect,
            ...(options.usageReportIntervalMs !== undefined
              ? { flushIntervalMs: options.usageReportIntervalMs }
              : {}),
          })
        : undefined;
    const endReports = () => {
      if (!usage) return;
      const last = usage.close().finally(() => lastReports.delete(last));
      lastReports.add(last);
    };
    const mcp = createQDashMcpServer(catalog, skills, {
      connect,
      ...(events ? { registerEvents: (server) => events.register(server, caller) } : {}),
      scrub: (text) => (credential ? credential.scrub(text) : withoutSecret(text, caller)),
      ...(webUrl ? { webUrl } : {}),
      ...(environment ? { environment } : {}),
      ...(caller.projectId ? { projectId: caller.projectId } : {}),
      log,
      ...(options.logEvent ? { logEvent: options.logEvent } : {}),
      enableTelemetry: options.enableTelemetry !== false,
      session: enableWrites,
      ...(options.waitProgressMs ? { waitProgressMs: options.waitProgressMs } : {}),
      ...(options.approvalTimeoutMs ? { approvalTimeoutMs: options.approvalTimeoutMs } : {}),
      ...(usage ? { usage } : {}),
    });
    return { mcp, endReports, credential };
  }

  async function answerOwned(
    session: McpSession,
    caller: RemoteCaller,
    req: IncomingMessage,
    res: ServerResponse,
    parsedBody?: unknown,
  ): Promise<void> {
    // Before the message is handled: an approval's answer resumes a call that then writes.
    session.credential?.renew(caller);
    // A GET stream only carries notifications: it keeps the session alive for its idle TTL
    // from when it opened, not forever.
    const done = store.begin(session, req.method !== "GET");
    res.once("close", done);
    await session.transport.handleRequest(req, res, parsedBody);
  }

  /** Answer a request while draining: only what finishes a running call (draining.ts). */
  async function answerWhileDraining(
    req: IncomingMessage,
    res: ServerResponse,
    caller: RemoteCaller,
  ): Promise<void> {
    const refuse = () =>
      sendRpcError(res, 503, -32000, "The server is shutting down; reconnect when it is back.", {
        "Retry-After": "5",
      });
    const header = req.headers[SESSION_HEADER];
    const session =
      enableWrites && typeof header === "string" ? store.owned(header, caller) : undefined;
    if (!session || (req.method !== "POST" && req.method !== "DELETE")) {
      refuse();
      return;
    }
    if (req.method === "DELETE") {
      await answerOwned(session, caller, req, res);
      return;
    }
    const read = await readJsonBody(req, maxBody);
    if (!read || !admittedWhileDraining(read.body)) {
      refuse();
      return;
    }
    await answerOwned(session, caller, req, res, read.body);
  }

  /** Answer a request with writes enabled: within its session, or creating one. */
  async function answerInSession(
    req: IncomingMessage,
    res: ServerResponse,
    caller: RemoteCaller,
  ): Promise<void> {
    const header = req.headers[SESSION_HEADER];
    const sessionId = typeof header === "string" ? header : undefined;
    if (sessionId !== undefined) {
      // Unknown and another caller's session are the same answer: nothing to probe.
      const session = store.owned(sessionId, caller);
      if (!session) {
        sendRpcError(res, 404, -32001, "Session not found");
        return;
      }
      await answerOwned(session, caller, req, res);
      return;
    }
    if (req.method !== "POST") {
      sendRpcError(res, 400, -32000, "Bad Request: Mcp-Session-Id header is required");
      return;
    }
    if (!store.reserve()) {
      sendRpcError(res, 503, -32000, "Too many MCP sessions; try again later.", {
        "Retry-After": "60",
      });
      return;
    }
    const { mcp, endReports, credential } = serverFor(caller);
    let reserved = true;
    const release = () => {
      if (reserved) store.release();
      reserved = false;
    };
    const transport: StreamableHTTPServerTransport = new StreamableHTTPServerTransport({
      sessionIdGenerator: () => randomUUID(),
      // Streams, so elicitation and progress reach the client while a call runs.
      enableJsonResponse: false,
      maxRequestBodySize: maxBody,
      onsessioninitialized: (id) => {
        release();
        store.add(id, transport, mcp, caller, credential);
      },
    });
    transport.onclose = () => {
      store.remove(transport.sessionId);
      void mcp.close();
      endReports();
    };
    res.once("close", () => {
      release();
      // Not an initialize request, or it failed: no session was made.
      if (transport.sessionId === undefined) {
        void transport.close();
        void mcp.close();
      }
    });
    await mcp.connect(transport);
    await transport.handleRequest(req, res);
  }

  async function answer(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const origin = req.headers.origin;
    if (origin !== undefined && !allowedOrigins.has(origin)) {
      sendRpcError(res, 403, -32000, "Origin not allowed");
      return;
    }
    const auth = callerFromHeaders(req.headers);
    if (!auth.ok) {
      sendAuthFailure(res, auth.failure);
      return;
    }
    if (!enableWrites && req.method !== "POST") {
      sendRpcError(
        res,
        405,
        -32000,
        "Method not allowed: this stateless server accepts POST only.",
        {
          Allow: "POST",
        },
      );
      return;
    }
    let caller = auth.caller;
    if (verify) {
      const verified = await verifyCaller(
        callerConnection(upstream, auth.caller),
        auth.caller.projectId,
      );
      if (!verified.ok) {
        if ("failure" in verified) sendAuthFailure(res, verified.failure);
        else
          sendRpcError(res, 502, -32000, "QDash could not be reached to check the bearer token.");
        return;
      }
      if (delegated) {
        if (!verified.userId) {
          sendRpcError(res, 403, -32000, "Missing linked account");
          return;
        }
        caller = { ...caller, accessUserId: verified.userId };
      }
      // The transport hands it to the calls of this request, which then need not ask again.
      Object.assign(req, { auth: verifiedAuth(auth.caller.token, verified.defaultProjectId) });
    }
    await dispatch(req, res, caller);
  }

  async function dispatch(req: IncomingMessage, res: ServerResponse, caller: RemoteCaller) {
    if (draining) {
      await answerWhileDraining(req, res, caller);
      return;
    }
    if (enableWrites) {
      await answerInSession(req, res, caller);
      return;
    }
    const { mcp, endReports } = serverFor(caller);
    const transport = new StreamableHTTPServerTransport({
      sessionIdGenerator: undefined,
      enableJsonResponse: true,
      maxRequestBodySize: maxBody,
    });
    res.once("close", () => {
      void transport.close();
      void mcp.close();
      endReports();
    });
    await mcp.connect(transport);
    await transport.handleRequest(req, res);
  }

  return {
    get active() {
      return active;
    },
    get sessions() {
      return store.size;
    },
    drain() {
      draining = true;
    },
    async close() {
      if (sweeper) clearInterval(sweeper);
      if (!delegated) await events?.close();
      await store.closeAll();
      await Promise.all(lastReports);
    },
    async handle(req, res) {
      // A GET stream stays open for the session's notifications: it holds no work to drain.
      let counted = req.method !== "GET";
      if (counted) active += 1;
      const release = () => {
        if (counted) active -= 1;
        counted = false;
      };
      res.once("close", release);
      try {
        await answer(req, res);
      } catch (error) {
        // Only the error's type: its message may quote a request.
        log(`[qdash-mcp] request failed: ${error instanceof Error ? error.name : "error"}`);
        sendRpcError(res, 500, -32603, "Internal server error");
      } finally {
        if (res.writableEnded) release();
      }
    },
  };
}

/** Serve both authentication modes on the existing runtime port, with isolated sessions. */
export function createRuntimeMcpHandler(
  options: QDashMcpOptions & { enableAccess: boolean },
): QDashMcpHandler {
  const events = eventService(options);
  const standard = createHandler(options, false, events);
  const host = options.webUrl
    ?.match(/^https:\/\/([a-z0-9-]+(?:\.[a-z0-9-]+)+)\/?$/i)?.[1]
    ?.toLowerCase();
  const access =
    options.enableAccess && host
      ? createHandler({ ...options, verifyCaller: true }, true, events)
      : undefined;
  return {
    get active() {
      return standard.active + (access?.active ?? 0);
    },
    get sessions() {
      return standard.sessions + (access?.sessions ?? 0);
    },
    drain() {
      standard.drain();
      access?.drain();
    },
    async close() {
      await Promise.all([standard.close(), access?.close()]);
    },
    async handle(req, res) {
      if (isMcpRequestTarget(req.url)) {
        if (/^Bearer +cfmcp\./i.test(req.headers.authorization ?? "")) {
          res.writeHead(403).end();
          return;
        }
        return standard.handle(req, res);
      }
      const project = /^\/mcp\/([A-Za-z0-9][A-Za-z0-9._:-]{0,127})$/.exec(req.url ?? "")?.[1];
      if (!access || !project || req.headers.host?.toLowerCase() !== host) {
        res.writeHead(404).end();
        return;
      }
      // Only the private API verifies this assertion. Ignore client credentials and project headers.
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
      req.headers["x-project-id"] = project;
      req.url = MCP_PATH;
      return access.handle(req, res);
    },
  };
}
