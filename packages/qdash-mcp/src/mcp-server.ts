/**
 * The MCP server both transports answer with: the fail-closed tool catalog (with writes unless
 * built read-only), the skill resources and tool routing guide, the skills extension, and the
 * diagnostic prompts.
 * The remote endpoint builds one per session, or per HTTP request when read-only,
 * acting as its caller; the local stdio server builds one for the profile it was started with.
 * Either way the instance works with any MCP transport, so tests can connect it in memory.
 */
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import {
  CallToolRequestSchema,
  ErrorCode,
  GetPromptRequestSchema,
  ListPromptsRequestSchema,
  ListResourcesRequestSchema,
  ListToolsRequestSchema,
  McpError,
  ReadResourceRequestSchema,
  type Resource,
} from "@modelcontextprotocol/sdk/types.js";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import { isFeedbackTool } from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";
import * as z from "zod";

import { TOOL_ROUTING_GUIDE_URI, toolRoutingGuide, withToolRoutingGuide } from "./guide.ts";
import {
  identityLine,
  instanceIdentity,
  withEnvironmentResource,
  type InstanceIdentity,
} from "./instance-identity.ts";
import { getQDashPrompt, QDASH_PROMPTS } from "./prompts.ts";
import type { SkillResources } from "./resources.ts";
import { SKILL_ENTRY_URI_PREFIX, SKILL_RESULT_FIELDS, SKILLS_EXTENSION } from "./skill-entries.ts";
import { elicitationApprover } from "./elicitation.ts";
import { createFeedbackSession, feedbackTurnedOff } from "./feedback.ts";
import type { RemoteToolCatalog } from "./tools.ts";

const SERVER_NAME = "qdash";
const SERVER_VERSION = "0.1.0";
// The MCP code for an unknown resource up to protocol version 2025-11-25, the latest the SDK
// speaks. The skills extension uses invalid params instead, so `skill://` URIs get that.
const RESOURCE_NOT_FOUND = -32002;

// Params are checked by the handlers: the SDK would report a schema mismatch as an internal
// error, not as invalid params.
const ListSkillsRequestSchema = z.object({
  method: z.literal("skills/list"),
  params: z.looseObject({ cursor: z.unknown().optional() }).optional(),
});
const GetSkillRequestSchema = z.object({
  method: z.literal("skills/get"),
  params: z.looseObject({ uri: z.unknown().optional() }).optional(),
});

const DATA =
  "QDash calibration data, read as the QDash user whose credentials this server connects with: chips, qubits, couplings, executions, task results, metrics, time series, figures, flows, and forum posts.";
const readOnly = (enableFeedback: boolean) =>
  `Every tool${enableFeedback ? " but qdash_give_feedback" : ""} only reads. Writes (running calibration runs or flows, sessions, commits, forum posts) are not available here; use the QDash web Agent or pi CLI, where the user approves each write.`;
const FEEDBACK =
  "When QDash or one of these tools itself gets in the way (a bug, a missing capability, a misleading description or response), report it once with qdash_give_feedback if it is offered, without secrets or measurement data, and continue your task.";
const WRITES = [
  "Writes are available. Each reviewed write (tools annotated destructiveHint: true, such as qdash_run_calibration or qdash_create_forum_post) runs only after the user approves that exact call in a form this server sends through MCP elicitation; a client without form elicitation cannot run them, and no argument approves one.",
  "qdash_create_calibration_plan stores a plan to review; running it is a reviewed qdash_run_calibration call that shows the stored plan.",
  "Session-granted writes act only inside an agent session the user approved once; QDash checks each call.",
  "Wait tools report progress when the request carries a progressToken, and stop when the call is cancelled.",
].join(" ");
const CODE_MODE = [
  "Code Mode is enabled: for analyses over many reads (drift across every qubit, statistics over many result pages), find script-callable read tools and their signatures with qdash_search, then run one read-only JavaScript analysis with qdash_execute, which calls them as `await tools.<name>(args)` in an isolated sandbox and returns only what the script returns.",
  "Scripts can only read: writes, approvals, plan proposals, waits, figures, and raw API access stay direct tool calls. Every limit breach or failed call is reported as an error, never as empty or cut-short data.",
].join(" ");
const RESOURCES =
  "Workflow guidance for QDash calibration is offered as resources under qdash://skills/; read qdash://skills/qdash first. Prompts (prompts/list) start common read-only diagnoses.";

// A skill's SKILL.md, not its reference documents (`qdash://skills/<skill>/<path>`).
const SKILL_URI = /^qdash:\/\/skills\/[^/]+$/;

/** One line per skill among `resources`, or null when there is none. */
function skillIndex(resources: readonly Resource[]): string | null {
  const lines = resources
    .filter((resource) => SKILL_URI.test(resource.uri))
    .map(({ uri, description }) => (description ? `- ${uri}: ${description}` : `- ${uri}`));
  return lines.length > 0 ? `Skills (read via resources/read):\n${lines.join("\n")}` : null;
}

/**
 * The `initialize` instructions: which QDash the server serves, when known, what the server is,
 * which skills it serves, then which tools to start with.
 */
export function serverInstructions(
  toolNames: Iterable<string>,
  options: {
    enableWrites?: boolean;
    enableCodeMode?: boolean;
    enableFeedback?: boolean;
    skills?: readonly Resource[];
  } & InstanceIdentity = {},
): string {
  const enableFeedback = options.enableFeedback !== false;
  const overview = [
    DATA,
    options.enableWrites !== false ? WRITES : readOnly(enableFeedback),
    ...(options.enableCodeMode !== false ? [CODE_MODE] : []),
    ...(enableFeedback ? [FEEDBACK] : []),
    RESOURCES,
  ].join(" ");
  const guide = toolRoutingGuide(toolNames);
  return [
    identityLine(instanceIdentity(options)),
    overview,
    skillIndex(options.skills ?? []),
    guide ? `Tool routing (also at ${TOOL_ROUTING_GUIDE_URI}):\n${guide}` : null,
  ]
    .filter((section) => section !== null)
    .join("\n\n");
}

/** How the tools of one server instance reach QDash. */
export interface McpToolBinding {
  /** The connection every QDash request of a call uses. */
  connect(): Promise<QDashConnection>;
  /** Applied to every text a result carries, so no credential leaves the server. */
  scrub(text: string): string;
  /** The QDash web UI address for links in results. */
  readonly webUrl?: string;
  /** The name of the QDash environment served, such as `staging`, shown to the client. */
  readonly environment?: string;
  /** The project the caller selected, shown to the client. */
  readonly projectId?: string;
  /** Where call outcomes are logged: the tool name and outcome only. */
  log(message: string): void;
  /** How often a wait reports that it still waits (default 15 s). */
  readonly waitProgressMs?: number;
  /** How long the user has to answer an approval (default 10 minutes). */
  readonly approvalTimeoutMs?: number;
}

/** Offer `catalog`'s tools on `mcp`, run as `binding`; every other name is refused. */
export function registerMcpTools(
  mcp: McpServer,
  catalog: RemoteToolCatalog,
  binding: McpToolBinding,
): void {
  const feedback = createFeedbackSession(() => mcp.server.getClientVersion());
  mcp.server.setRequestHandler(ListToolsRequestSchema, async () => {
    const hidden = catalog.enableFeedback && (await feedbackTurnedOff(binding.connect));
    return { tools: catalog.tools.filter(({ name }) => !(hidden && isFeedbackTool(name))) };
  });
  mcp.server.setRequestHandler(CallToolRequestSchema, async (request, extra) => {
    const started = Date.now();
    const progressToken = request.params._meta?.progressToken;
    let progress = 0;
    const onProgress =
      progressToken === undefined
        ? undefined
        : (message: string) => {
            progress += 1;
            // Scrubbed by the catalog already; a client that went away must not fail the call.
            extra
              .sendNotification({
                method: "notifications/progress",
                params: { progressToken, progress, message: binding.scrub(message) },
              })
              .catch(() => undefined);
          };
    // Read-only as well: the user may have to approve feedback there.
    const approve = elicitationApprover(
      mcp.server,
      extra.requestId,
      binding.scrub,
      binding.approvalTimeoutMs,
    );
    const result = await catalog.call(request.params.name, request.params.arguments, {
      connect: binding.connect,
      signal: extra.signal,
      ...(binding.webUrl ? { webUrl: binding.webUrl } : {}),
      scrub: binding.scrub,
      ...(approve ? { approve } : {}),
      feedback,
      ...(onProgress ? { onProgress } : {}),
      ...(binding.waitProgressMs ? { waitProgressMs: binding.waitProgressMs } : {}),
    });
    // Tool names are the server's own or refused; arguments and results are never logged.
    const name = catalog.has(request.params.name) ? request.params.name : "(refused)";
    binding.log(
      `[qdash-mcp] tools/call ${name} ${result.isError ? "error" : "ok"} ${Date.now() - started}ms`,
    );
    return result;
  });
}

/** Offer the skill documents on `mcp` as `qdash://skills/...` and `skill://...` resources. */
export function registerSkillResources(mcp: McpServer, skills: SkillResources): void {
  mcp.server.setRequestHandler(ListResourcesRequestSchema, () => ({
    resources: [...skills.resources],
  }));
  mcp.server.setRequestHandler(ReadResourceRequestSchema, (request) => {
    const { uri } = request.params;
    const result = skills.read(uri);
    if (result) return result;
    const code = uri.startsWith(SKILL_ENTRY_URI_PREFIX)
      ? ErrorCode.InvalidParams
      : RESOURCE_NOT_FOUND;
    throw new McpError(code, "Resource not found");
  });
}

/**
 * Offer the skills on `mcp` through the methods of the Skills over MCP extension (SEP-2640).
 * The listing is one page, so every cursor is invalid. Errors never quote the request.
 */
export function registerSkillsExtension(mcp: McpServer, skills: SkillResources): void {
  mcp.server.setRequestHandler(ListSkillsRequestSchema, (request) => {
    if (request.params?.cursor !== undefined) {
      throw new McpError(ErrorCode.InvalidParams, "Invalid cursor");
    }
    return { ...SKILL_RESULT_FIELDS, skills: [...skills.skills] };
  });
  mcp.server.setRequestHandler(GetSkillRequestSchema, (request) => {
    const skill = skills.skills.find((entry) => entry.uri === request.params?.uri);
    if (!skill) throw new McpError(ErrorCode.InvalidParams, "Skill not found");
    return { ...SKILL_RESULT_FIELDS, skill };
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
 * A QDash MCP server with tools, prompts, the skills extension, and resources for skills,
 * tool routing, and the connected environment. Connect it to any transport.
 */
export function createQDashMcpServer(
  catalog: RemoteToolCatalog,
  skills: SkillResources,
  binding: McpToolBinding,
): McpServer {
  const toolNames = catalog.tools.map((tool) => tool.name);
  const identity = instanceIdentity(binding, binding.scrub);
  const mcp = new McpServer(
    {
      name: SERVER_NAME,
      version: SERVER_VERSION,
      ...(identity.environment ? { title: `QDash (${identity.environment})` } : {}),
    },
    {
      capabilities: {
        tools: {},
        resources: {},
        prompts: {},
        extensions: { [SKILLS_EXTENSION]: {} },
      },
      instructions: serverInstructions(toolNames, {
        enableWrites: catalog.enableWrites,
        enableCodeMode: catalog.enableCodeMode,
        enableFeedback: catalog.enableFeedback,
        skills: skills.resources,
        ...identity,
      }),
    },
  );
  // Links in results use the checked address too; without one they derive from the API's.
  const { webUrl: _unchecked, ...unlinked } = binding;
  registerMcpTools(mcp, catalog, {
    ...unlinked,
    ...(identity.webUrl ? { webUrl: identity.webUrl } : {}),
  });
  const resources = withEnvironmentResource(skills, {
    ...identity,
    writesEnabled: catalog.enableWrites,
    codeMode: catalog.enableCodeMode,
  });
  registerSkillResources(mcp, withToolRoutingGuide(resources, toolNames));
  registerSkillsExtension(mcp, resources);
  registerPrompts(mcp, binding.scrub);
  return mcp;
}
