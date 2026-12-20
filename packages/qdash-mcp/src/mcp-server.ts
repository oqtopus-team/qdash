/**
 * The MCP server both transports answer with: the read-only, fail-closed tool catalog, the
 * skill resources and tool routing guide, and the diagnostic prompts. The remote endpoint builds one per HTTP request, acting as that request's
 * caller; the local stdio server builds one for the profile it was started with. Either way
 * the instance works with any MCP transport, so tests can connect it in memory.
 */
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import {
  CallToolRequestSchema,
  GetPromptRequestSchema,
  ListPromptsRequestSchema,
  ListResourcesRequestSchema,
  ListToolsRequestSchema,
  McpError,
  ReadResourceRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";

import { TOOL_ROUTING_GUIDE_URI, toolRoutingGuide, withToolRoutingGuide } from "./guide.ts";
import { getQDashPrompt, QDASH_PROMPTS } from "./prompts.ts";
import type { SkillResources } from "./resources.ts";
import type { RemoteToolCatalog } from "./tools.ts";

const SERVER_NAME = "qdash";
const SERVER_VERSION = "0.1.0";
// The MCP code for an unknown resource.
const RESOURCE_NOT_FOUND = -32002;

const OVERVIEW = [
  "QDash calibration data, read as the QDash user whose credentials this server connects with: chips, qubits, couplings, executions, task results, metrics, time series, figures, flows, and forum posts.",
  "Every tool only reads. Writes (running pipelines or flows, sessions, commits, forum posts) are not available here; use the QDash web Agent or pi CLI, where the user approves each write.",
  "Workflow guidance for QDash calibration is offered as resources under qdash://skills/; read qdash://skills/qdash first. Prompts (prompts/list) start common read-only diagnoses.",
].join(" ");

/** The `initialize` instructions: what the server is, then which tools to start with. */
export function serverInstructions(toolNames: Iterable<string>): string {
  const guide = toolRoutingGuide(toolNames);
  if (!guide) return OVERVIEW;
  return `${OVERVIEW}\n\nTool routing (also at ${TOOL_ROUTING_GUIDE_URI}):\n${guide}`;
}

/** How the tools of one server instance reach QDash. */
export interface McpToolBinding {
  /** The connection every QDash request of a call uses. */
  connect(): Promise<QDashConnection>;
  /** Applied to every text a result carries, so no credential leaves the server. */
  scrub(text: string): string;
  /** The QDash web UI address for links in results. */
  readonly webUrl?: string;
  /** Where call outcomes are logged: the tool name and outcome only. */
  log(message: string): void;
}

/** Offer `catalog`'s tools on `mcp`, run as `binding`; every other name is refused. */
export function registerMcpTools(
  mcp: McpServer,
  catalog: RemoteToolCatalog,
  binding: McpToolBinding,
): void {
  mcp.server.setRequestHandler(ListToolsRequestSchema, () => ({ tools: [...catalog.tools] }));
  mcp.server.setRequestHandler(CallToolRequestSchema, async (request, extra) => {
    const started = Date.now();
    const result = await catalog.call(request.params.name, request.params.arguments, {
      connect: binding.connect,
      signal: extra.signal,
      ...(binding.webUrl ? { webUrl: binding.webUrl } : {}),
      scrub: binding.scrub,
    });
    // Tool names are the server's own or refused; arguments and results are never logged.
    const name = catalog.has(request.params.name) ? request.params.name : "(refused)";
    binding.log(
      `[qdash-mcp] tools/call ${name} ${result.isError ? "error" : "ok"} ${Date.now() - started}ms`,
    );
    return result;
  });
}

/** Offer the skill documents on `mcp` as `qdash://skills/...` resources. */
export function registerSkillResources(mcp: McpServer, skills: SkillResources): void {
  mcp.server.setRequestHandler(ListResourcesRequestSchema, () => ({
    resources: [...skills.resources],
  }));
  mcp.server.setRequestHandler(ReadResourceRequestSchema, (request) => {
    const result = skills.read(request.params.uri);
    if (!result) throw new McpError(RESOURCE_NOT_FOUND, "Resource not found");
    return result;
  });
}

/**
 * Offer the read-only diagnostic prompts on `mcp`; an unknown name is an invalid-params error.
 * A prompt and its errors quote the caller's name and arguments, so both pass `scrub`.
 */
export function registerPrompts(mcp: McpServer, scrub: (text: string) => string): void {
  mcp.server.setRequestHandler(ListPromptsRequestSchema, () => ({ prompts: [...QDASH_PROMPTS] }));
  mcp.server.setRequestHandler(GetPromptRequestSchema, (request) =>
    getQDashPrompt(request.params.name, request.params.arguments, scrub),
  );
}

/**
 * A QDash MCP server instance with the tools, the skills and routing guide as resources, and
 * the prompts; connect it to any transport.
 */
export function createQDashMcpServer(
  catalog: RemoteToolCatalog,
  skills: SkillResources,
  binding: McpToolBinding,
): McpServer {
  const toolNames = catalog.tools.map((tool) => tool.name);
  const mcp = new McpServer(
    { name: SERVER_NAME, version: SERVER_VERSION },
    {
      capabilities: { tools: {}, resources: {}, prompts: {} },
      instructions: serverInstructions(toolNames),
    },
  );
  registerMcpTools(mcp, catalog, binding);
  registerSkillResources(mcp, withToolRoutingGuide(skills, toolNames));
  registerPrompts(mcp, binding.scrub);
  return mcp;
}
