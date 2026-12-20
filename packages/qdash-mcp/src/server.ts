/**
 * The remote MCP endpoint: Streamable HTTP, stateless. Each POST carries the caller's QDash
 * bearer token, is checked against QDash, and is answered by its own MCP server instance whose
 * tools connect as that caller only, so no state, token, or project is shared between
 * requests. Without sessions there is no server-initiated stream to open with GET and no
 * session to end with DELETE; both are answered 405, as the transport specification allows.
 */
import type { IncomingMessage, ServerResponse } from "node:http";

import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";

import { callerFromHeaders, withoutSecret, wwwAuthenticate, type AuthFailure } from "./auth.ts";
import { callerConnection, verifyCaller, type QDashUpstream } from "./connection.ts";
import { createQDashMcpServer } from "./mcp-server.ts";
import { loadSkillResources } from "./resources.ts";
import { remoteToolCatalog } from "./tools.ts";

export const MCP_PATH = "/mcp";
const DEFAULT_MAX_BODY_BYTES = 4 * 1024 * 1024;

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
    const caller = auth.caller;
    const mcp = createQDashMcpServer(catalog, skills, {
      connect: callerConnection(upstream, caller),
      scrub: (text) => withoutSecret(text, caller),
      ...(webUrl ? { webUrl } : {}),
      log,
    });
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
