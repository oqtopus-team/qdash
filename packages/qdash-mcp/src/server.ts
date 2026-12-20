/**
 * The remote MCP endpoint: Streamable HTTP, stateless. Each POST carries the caller's QDash
 * bearer token, is checked against QDash, and is answered by its own MCP server instance whose
 * tools connect as that caller only, so no state, token, or project is shared between
 * requests. Without sessions there is no server-initiated stream to open with GET and no
 * session to end with DELETE; both are answered 405, as the transport specification allows.
 */
import type { IncomingMessage, ServerResponse } from "node:http";

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import {
  CallToolRequestSchema,
  McpError,
  ListResourcesRequestSchema,
  ListToolsRequestSchema,
  ReadResourceRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";

import {
  callerFromHeaders,
  withoutSecret,
  wwwAuthenticate,
  type AuthFailure,
  type RemoteCaller,
} from "./auth.ts";
import { callerConnection, verifyCaller, type QDashUpstream } from "./connection.ts";
import { loadSkillResources, type SkillResources } from "./resources.ts";
import { remoteToolCatalog, type RemoteToolCatalog } from "./tools.ts";

export const MCP_PATH = "/mcp";
const SERVER_NAME = "qdash";
const SERVER_VERSION = "0.1.0";
const DEFAULT_MAX_BODY_BYTES = 4 * 1024 * 1024;
const RESOURCE_NOT_FOUND = -32002;

const INSTRUCTIONS = [
  "QDash calibration data, read as the user whose QDash token this connection carries: chips, qubits, couplings, executions, task results, metrics, time series, figures, flows, and forum posts.",
  "Every tool only reads. Writes (running pipelines or flows, sessions, commits, forum posts) are not available here; use the QDash web Agent or pi CLI, where the user approves each write.",
  "Workflow guidance for QDash calibration is offered as resources under qdash://skills/; read qdash://skills/qdash first.",
].join(" ");

export interface QDashMcpOptions extends QDashUpstream {
  /** Skill documents to offer as resources (default: pi-qdash's skills directory). */
  readonly skillsDir?: string;
  /**
   * Browser origins allowed to call the endpoint. A request with any other `Origin` header is
   * refused (DNS rebinding protection); requests without one, as MCP clients send, pass.
   */
  readonly allowedOrigins?: readonly string[];
  /**
   * The QDash web UI address for links in tool results, from the server's own configuration
   * (never a request); without it, links derive from `baseUrl`.
   */
  readonly webUrl?: string;
  /** Check each request's token, and its project when named, with QDash (default true). */
  readonly verifyCaller?: boolean;
  /** Largest request body read, in bytes (default 4 MiB). */
  readonly maxRequestBodyBytes?: number;
  /** Where request outcomes are logged; never with a token, header, or argument. */
  readonly log?: (message: string) => void;
}

export interface QDashMcpHandler {
  /** Answer one request to the MCP endpoint (any method). */
  handle(req: IncomingMessage, res: ServerResponse): Promise<void>;
  /** Requests being answered, for a graceful shutdown to wait on. */
  readonly active: number;
}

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

/** One MCP server instance for one request, acting as `caller`. */
function requestServer(
  catalog: RemoteToolCatalog,
  skills: SkillResources,
  upstream: QDashUpstream,
  caller: RemoteCaller,
  webUrl: string | undefined,
  log: (message: string) => void,
): McpServer {
  const mcp = new McpServer(
    { name: SERVER_NAME, version: SERVER_VERSION },
    { capabilities: { tools: {}, resources: {} }, instructions: INSTRUCTIONS },
  );
  const connect = callerConnection(upstream, caller);
  const scrub = (text: string) => withoutSecret(text, caller);
  mcp.server.setRequestHandler(ListToolsRequestSchema, () => ({ tools: [...catalog.tools] }));
  mcp.server.setRequestHandler(CallToolRequestSchema, async (request, extra) => {
    const started = Date.now();
    const result = await catalog.call(request.params.name, request.params.arguments, {
      connect,
      signal: extra.signal,
      ...(webUrl ? { webUrl } : {}),
      scrub,
    });
    // Tool names are the server's own or refused; arguments and results are never logged.
    const name = catalog.has(request.params.name) ? request.params.name : "(refused)";
    log(
      `[qdash-mcp] tools/call ${name} ${result.isError ? "error" : "ok"} ${Date.now() - started}ms`,
    );
    return result;
  });
  mcp.server.setRequestHandler(ListResourcesRequestSchema, () => ({
    resources: [...skills.resources],
  }));
  mcp.server.setRequestHandler(ReadResourceRequestSchema, (request) => {
    const result = skills.read(request.params.uri);
    // -32002 is the MCP code for an unknown resource.
    if (!result) throw new McpError(RESOURCE_NOT_FOUND, "Resource not found");
    return result;
  });
  return mcp;
}

/** Build the handler of the MCP endpoint; the tools and skills are indexed once, here. */
export function createQDashMcpHandler(options: QDashMcpOptions): QDashMcpHandler {
  const upstream: QDashUpstream = {
    baseUrl: new URL(options.baseUrl).href.replace(/\/+$/, ""),
    ...(options.fetch ? { fetch: options.fetch } : {}),
  };
  const catalog = remoteToolCatalog();
  const skills = loadSkillResources(options.skillsDir);
  const allowedOrigins = new Set(options.allowedOrigins ?? []);
  const verify = options.verifyCaller ?? true;
  const webUrl = options.webUrl?.trim() || undefined;
  const maxBody = options.maxRequestBodyBytes ?? DEFAULT_MAX_BODY_BYTES;
  const log = options.log ?? ((message: string) => console.log(message));
  let active = 0;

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
    if (req.method !== "POST") {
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
    }
    const mcp = requestServer(catalog, skills, upstream, auth.caller, webUrl, log);
    const transport = new StreamableHTTPServerTransport({
      sessionIdGenerator: undefined,
      enableJsonResponse: true,
      maxRequestBodySize: maxBody,
    });
    res.once("close", () => {
      void transport.close();
      void mcp.close();
    });
    await mcp.connect(transport);
    await transport.handleRequest(req, res);
  }

  return {
    get active() {
      return active;
    },
    async handle(req, res) {
      active += 1;
      let counted = true;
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
