import { join } from "node:path";
import { readFileSync } from "node:fs";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";

import {
  codeModeByEnv,
  createRuntimeMcpHandler,
  feedbackByEnv,
  isMcpRequestTarget,
  isWebUrl,
  parseEnvironmentName,
  readOnlyByEnv,
  telemetryByEnv,
} from "@oqtopus-team/qdash-mcp";

import { runtimeAssets } from "./config/runtime-assets.ts";
import { listenAddressOrExit } from "./server/command.ts";
import {
  ensureRuntimeTokenFile,
  hasBearerToken,
  readJsonBody,
  RequestError,
  runtimeToken,
  sendJson,
} from "./server/http.ts";
import { handleActiveChat, handleChat } from "./server/chat-routes.ts";
import { handleCompact, handleContext, handleHandoff } from "./server/context-routes.ts";
import { handleEvaluate, handleEvaluationPrompts } from "./server/evaluation-routes.ts";
import { handleSteer, handleSteerStatus } from "./server/steer-routes.ts";
import { gracefulShutdown, shutdownGraceMs } from "./server/shutdown.ts";
import { handleAbortChat, handleBranch, handleDeleteSession } from "./server/store-routes.ts";
import type { ServerContext, StoreHold } from "./server/stores.ts";
import { SharedRuntime } from "./runtime.ts";

// Only the process started from this file, or as the executable, owns its command line and
// signals; a test that imports the server keeps its runner's own.
const OWNS_PROCESS = import.meta.main || runtimeAssets().executable === true;
const ADDRESS = listenAddressOrExit(OWNS_PROCESS ? process.argv.slice(2) : []);
// Optional turn budgets, both off by default: a turn runs until it answers or
// the user stops it (POST /chat/abort). Calibrations take as long as they take,
// and a tool waiting on one must not be cut off by the clock. Set
// CHAT_WRAP_UP_MS to steer the model to answer with what it has after that
// long, and CHAT_TIMEOUT_MS to abort a turn outright.
const CHAT_WRAP_UP_MS = Number(process.env.CHAT_WRAP_UP_MS ?? 0);
const CHAT_TIMEOUT_MS = Number(process.env.CHAT_TIMEOUT_MS ?? 0);
// A quiet turn (a tool polling an execution) sends a ping this often so the
// proxies between here and the browser do not take silence for a dead stream.
const CHAT_PING_MS = Number(process.env.CHAT_PING_MS ?? 15_000);
const MAX_BODY_BYTES = Number(process.env.MAX_REQUEST_BODY_BYTES ?? 20 * 1024 * 1024);
// How long a stop of a chat whose work only the store remembers waits for that
// work to end, when it may start scheduling (see stored-stop.ts).
const STORED_STOP_SETTLE_MS = Number(process.env.STORED_STOP_SETTLE_MS ?? 5_000);
ensureRuntimeTokenFile();
const RUNTIME_TOKEN = runtimeToken();

const runtime = await SharedRuntime.create();
console.log(`[agent-runtime] tools: ${runtime.listToolNames().join(", ")}`);

// The remote MCP endpoint (packages/qdash-mcp). Its callers are QDash users: each request
// carries a QDash bearer at /mcp or an Access assertion at /mcp/<project-id>. The
// runtime bearer secret is neither required nor accepted there.
const QDASH_BASE_URL = process.env.QDASH_BASE_URL?.trim();
// QDASH_WEB_URL, the browser-facing address, is read once here for links in tool results;
// tools inside a remote call never read the environment themselves.
const QDASH_WEB_URL = process.env.QDASH_WEB_URL?.trim();
const MCP_WEB_URL_VALID = QDASH_WEB_URL !== undefined && isWebUrl(QDASH_WEB_URL);
// ENV names this deployment to MCP clients connected to several of them. It is only a label, so
// an unusable value is left out rather than stopping the Agent.
const MCP_ENVIRONMENT = parseEnvironmentName(process.env.ENV);
// Writes are offered over sessions, each reviewed write approved by its user through MCP
// elicitation (a client without it cannot run one); QDASH_MCP_READ_ONLY=1 or true opts out.
const MCP_ENABLE_WRITES = !readOnlyByEnv(process.env);
// Code Mode (qdash_search and qdash_execute: read-only scripts in a QuickJS sandbox) is on;
// QDASH_MCP_CODE_MODE=0 or false opts out.
const MCP_ENABLE_CODE_MODE = codeModeByEnv(process.env);
// qdash_give_feedback is offered, read-only as well; QDASH_MCP_FEEDBACK=0 or false opts out.
const MCP_ENABLE_FEEDBACK = feedbackByEnv(process.env);
// A JSON log line per tool call, without arguments or results; QDASH_MCP_TELEMETRY=0 or false
// opts out.
const MCP_ENABLE_TELEMETRY = telemetryByEnv(process.env);
const eventInbox = process.env.QDASH_MCP_EVENT_INBOX;
const eventHost = process.env.QDASH_MCP_EVENT_HOST;
const mcp = QDASH_BASE_URL
  ? createRuntimeMcpHandler({
      baseUrl: QDASH_BASE_URL,
      ...(eventInbox
        ? {
            executionEvents: {
              inbox: eventInbox,
              ...(eventHost ? { host: eventHost } : {}),
              stateFile:
                process.env.QDASH_MCP_EVENT_STATE ??
                join(process.env.AGENT_STATE_DIR?.trim() || "/app/state", "mcp-events.enc"),
              key: readFileSync(
                process.env.QDASH_MCP_EVENT_KEY_FILE ?? "/run/secrets/mcp_event_key",
              ),
            },
          }
        : {}),
      enableAccess: Boolean(process.env.QDASH_CF_MCP_AUD?.trim()),
      ...(MCP_WEB_URL_VALID ? { webUrl: QDASH_WEB_URL } : {}),
      ...(MCP_ENVIRONMENT.environment ? { environment: MCP_ENVIRONMENT.environment } : {}),
      enableWrites: MCP_ENABLE_WRITES,
      enableCodeMode: MCP_ENABLE_CODE_MODE,
      enableFeedback: MCP_ENABLE_FEEDBACK,
      enableTelemetry: MCP_ENABLE_TELEMETRY,
      ...runtimeAssets().mcp,
    })
  : undefined;
if (mcp) {
  if (QDASH_WEB_URL && !MCP_WEB_URL_VALID) {
    console.warn(
      "[agent-runtime] remote MCP: QDASH_WEB_URL is ignored: it must be an http:// or https:// URL without credentials, a query, or a fragment",
    );
  }
  if (MCP_ENVIRONMENT.invalid) {
    console.warn("[agent-runtime] remote MCP: ENV is ignored: it must be one short line of text");
  }
  console.log(
    `[agent-runtime] remote MCP at /mcp: ${MCP_ENABLE_WRITES ? "writes enabled (elicitation approval)" : "read-only"}`,
  );
  console.log(
    `[agent-runtime] remote MCP Code Mode: ${MCP_ENABLE_CODE_MODE ? "on (qdash_search, qdash_execute)" : "off"}`,
  );
}

/**
 * What holds each store, by owner and store session (see StoreHold): one open
 * writer per SQLite store, so the routes wait for each other through it.
 */
const stores = new Map<string, StoreHold>();
/** Readers of each store without a hold (see `ServerContext.readers`). */
const readers = new Map<string, number>();
const ctx: ServerContext = {
  runtime,
  stores,
  readers,
  config: {
    maxBodyBytes: MAX_BODY_BYTES,
    chatTiming: { wrapUpMs: CHAT_WRAP_UP_MS, timeoutMs: CHAT_TIMEOUT_MS, pingMs: CHAT_PING_MS },
    storedStopSettleMs: STORED_STOP_SETTLE_MS,
  },
  load: { evaluating: 0 },
};

/** Require the shared internal bearer secret for every mutating runtime route. */
function authorized(req: IncomingMessage): boolean {
  return hasBearerToken(req.headers.authorization, RUNTIME_TOKEN);
}

/** Report liveness and load: running chat turns and planner-less evaluations. */
function sendHealth(res: ServerResponse): void {
  sendJson(res, shutdown.draining ? 503 : 200, {
    status: shutdown.draining ? "draining" : "ok",
    running: [...stores.values()].filter((hold) => hold.kind === "chat").length,
    evaluating: ctx.load.evaluating,
  });
}

/** The system prompt a chat would start with, for the user's own instructions. */
function handleSystemPrompt(req: IncomingMessage, res: ServerResponse): Promise<void> {
  return readJsonBody<{ user_instructions?: unknown }>(req, MAX_BODY_BYTES).then((body) =>
    sendJson(
      res,
      200,
      runtime.chatSystemPrompt(
        typeof body.user_instructions === "string" ? body.user_instructions : undefined,
      ),
    ),
  );
}

function handleSkills(res: ServerResponse): void {
  sendJson(res, 200, { skills: runtime.chatSkills() });
}

function handleChatModels(res: ServerResponse): Promise<void> {
  return Promise.all([runtime.chatModels(), runtime.evaluationModels()]).then(
    ([chatModels, evaluationModels]) =>
      sendJson(res, 200, { chat_models: chatModels, evaluation_models: evaluationModels }),
  );
}

/**
 * A route that requires the runtime bearer secret, matched on the method and the
 * exact URL (a query string does not match). A promise `handle` returns is
 * caught by handleRouteError and logged under `label`; an error `handle` throws
 * synchronously is not caught and escapes the request listener.
 */
interface ProtectedRoute {
  method: "GET" | "POST" | "DELETE";
  url: string;
  label: string;
  handle: (req: IncomingMessage, res: ServerResponse) => Promise<void> | void;
}

/** A route handler of `src/server/` bound to this server's context. */
function bound(
  handler: (ctx: ServerContext, req: IncomingMessage, res: ServerResponse) => Promise<void>,
): ProtectedRoute["handle"] {
  return (req, res) => handler(ctx, req, res);
}

const PROTECTED_ROUTES: readonly ProtectedRoute[] = [
  { method: "POST", url: "/evaluate", label: "evaluate", handle: bound(handleEvaluate) },
  {
    method: "POST",
    url: "/evaluation-prompts",
    label: "evaluation-prompts",
    handle: bound(handleEvaluationPrompts),
  },
  { method: "POST", url: "/chat", label: "request", handle: bound(handleChat) },
  { method: "POST", url: "/system-prompt", label: "system prompt", handle: handleSystemPrompt },
  { method: "GET", url: "/skills", label: "skills", handle: (_req, res) => handleSkills(res) },
  {
    method: "GET",
    url: "/chat-models",
    label: "chat models",
    handle: (_req, res) => handleChatModels(res),
  },
  { method: "POST", url: "/chat/active", label: "active turn", handle: bound(handleActiveChat) },
  {
    method: "POST",
    url: "/chat/steer/status",
    label: "steer status",
    handle: bound(handleSteerStatus),
  },
  { method: "POST", url: "/chat/steer", label: "steer", handle: bound(handleSteer) },
  { method: "POST", url: "/chat/abort", label: "abort", handle: bound(handleAbortChat) },
  { method: "POST", url: "/chat/branch", label: "branch", handle: bound(handleBranch) },
  { method: "POST", url: "/chat/context", label: "context", handle: bound(handleContext) },
  { method: "POST", url: "/chat/compact", label: "compact", handle: bound(handleCompact) },
  { method: "POST", url: "/chat/handoff", label: "handoff", handle: bound(handleHandoff) },
  {
    method: "DELETE",
    url: "/session",
    label: "session delete",
    handle: bound(handleDeleteSession),
  },
];

/** The protected route a request names, if any. */
function protectedRouteFor(req: IncomingMessage): ProtectedRoute | undefined {
  return PROTECTED_ROUTES.find((route) => route.method === req.method && route.url === req.url);
}

/** Answer the remote MCP endpoint, which authenticates its callers itself. */
function handleMcp(req: IncomingMessage, res: ServerResponse): void {
  // Draining, the endpoint itself admits only the answers its running calls wait for.
  if (shutdown.draining && !mcp) {
    sendJson(res, 503, { error: "draining" });
    return;
  }
  if (!mcp) {
    sendJson(res, 503, { error: "remote MCP is not configured: QDASH_BASE_URL is not set" });
    return;
  }
  mcp.handle(req, res).catch((error: unknown) => handleRouteError(res, error, "mcp"));
}

// Health and the remote MCP endpoint are the only routes open without the runtime
// bearer; MCP authenticates the caller through the QDash API. Every other route is
// refused before its body is read when the runtime bearer is missing or wrong.
const server = createServer((req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    sendHealth(res);
    return;
  }
  if (isMcpRequestTarget(req.url) || req.url?.startsWith("/mcp/")) {
    handleMcp(req, res);
    return;
  }
  const route = protectedRouteFor(req);
  if (!route) {
    res.writeHead(404).end();
    return;
  }
  // Draining, the server keeps listening for the remote MCP endpoint only: no new work starts.
  if (shutdown.draining) {
    sendJson(res, 503, { error: "draining" });
    return;
  }
  if (!authorized(req)) {
    sendJson(res, 401, { error: "unauthorized" });
    return;
  }
  const pending = route.handle(req, res);
  if (pending) pending.catch((error: unknown) => handleRouteError(res, error, route.label));
});

/** Map route failures without exposing internal exception details. */
function handleRouteError(res: ServerResponse, error: unknown, route: string): void {
  console.error(`[agent-runtime] ${route} failed:`, error);
  if (res.headersSent) {
    if (!res.writableEnded) res.end();
    return;
  }
  if (error instanceof RequestError) {
    sendJson(res, error.status, { error: error.message });
  } else {
    sendJson(res, 500, { error: "internal server error" });
  }
}

// On SIGTERM (container stop) or SIGINT, refuse new work (503) and let open
// stores close and running evaluations finish before exiting, within
// AGENT_RUNTIME_SHUTDOWN_GRACE_MS.
const shutdown = gracefulShutdown({
  server,
  holds: stores,
  readers,
  load: ctx.load,
  ...(mcp ? { remote: mcp } : {}),
  dispose: () => runtime.dispose(),
  graceMs: shutdownGraceMs(process.env.AGENT_RUNTIME_SHUTDOWN_GRACE_MS),
  exit: (code) => process.exit(code),
});
if (OWNS_PROCESS) {
  for (const signal of ["SIGTERM", "SIGINT"] as const) {
    process.on(signal, () => void shutdown.shutdown(signal));
  }
  server.once("error", (error: NodeJS.ErrnoException) => {
    // The host is left out: it may be a credential pasted into the wrong variable.
    console.error(
      `[agent-runtime] cannot listen on port ${ADDRESS.port} (${error.code ?? error.name})`,
    );
    process.exit(1);
  });
}

server.listen({ ...ADDRESS }, () => {
  const bound = server.address() as AddressInfo;
  // Without a host the server answers on every interface, so only the port is named.
  const host = bound.family === "IPv6" ? `[${bound.address}]` : bound.address;
  console.log(
    `[agent-runtime] listening on ${ADDRESS.host === undefined ? "" : `http://${host}`}:${bound.port}`,
  );
});
