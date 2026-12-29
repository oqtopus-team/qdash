/**
 * The MCP server both transports answer with: the fail-closed tool catalog (with writes unless
 * built read-only), the skill resources and tool routing guide, the skills extension, and the
 * diagnostic prompts.
 * The remote endpoint builds one per session, or per HTTP request when read-only,
 * acting as its caller; the local stdio server builds one for the profile it was started with.
 * Either way the instance works with any MCP transport, so tests can connect it in memory.
 */
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { Protocol, type RequestHandlerExtra } from "@modelcontextprotocol/sdk/shared/protocol.js";
import {
  CallToolRequestSchema,
  ErrorCode,
  GetPromptRequestSchema,
  isTaskAugmentedRequestParams,
  ListPromptsRequestSchema,
  ListResourcesRequestSchema,
  ListToolsRequestSchema,
  McpError,
  ReadResourceRequestSchema,
  type CallToolResult,
  type Resource,
  type ServerNotification,
  type ServerRequest,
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
import { pinInvocation } from "./invocation.ts";
import { REFUSED_TOOL } from "./metadata.ts";
import {
  contentBytes,
  createToolCallTelemetry,
  type ToolCallErrorCode,
  type ToolCallObserver,
} from "./telemetry.ts";
import type { RemoteToolCatalog } from "./tools.ts";
import type { UsageReporter } from "./usage.ts";

const SERVER_NAME = "qdash";
const SERVER_VERSION = "0.1.0";
// The MCP code for an unknown resource up to protocol version 2025-11-25, the latest the SDK
// speaks. The skills extension uses invalid params instead, so `skill://` URIs get that.
const RESOURCE_NOT_FOUND = -32002;

// Params are checked by the handlers: the SDK would report a schema mismatch as an internal
// error, not as invalid params.
const AnyToolCallSchema = z.object({
  method: z.literal("tools/call"),
  params: z.unknown().optional(),
});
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
const FEEDBACK = [
  "Only consider feedback if qdash_give_feedback is listed. Omit secrets, personal information, and measurement data even from drafts. Skip routine tasks, normal calibration or hardware failures, and issues already reported this session.",
  "For a researcher's own suggestion, such as a missing comparison or a repeated manual workaround they find tedious, finish the task first. Never interrupt an experiment or troubleshooting.",
  "Only when they express such friction, at most once per session, show a one-sentence draft in their language and ask whether to share it in the project Forum, edit it, or skip it. Mention that new threads can notify Slack. Only call qdash_give_feedback after explicit consent to the final draft, even in auto mode. Silence or a refusal ends the offer. Respect any additional approval form and distinguish a returned draft from a posted report.",
  "For a separate QDash or tool problem you encountered yourself, report it once with qdash_give_feedback if it is offered and continue your task.",
].join(" ");
const WRITES = [
  "Writes are available. Each reviewed write (tools annotated destructiveHint: true, such as qdash_run_calibration or qdash_create_forum_post) runs only after the user approves that exact call in a form this server sends through MCP elicitation; a client without form elicitation cannot run them, and no argument approves one.",
  "qdash_create_calibration_plan stores a plan to review; running it is a reviewed qdash_run_calibration call that shows the stored plan.",
  "Session-granted writes act only inside an agent session the user approved once; QDash checks each call.",
  "Wait tools report progress when the request carries a progressToken, and stop when the call is cancelled.",
].join(" ");
const CODE_MODE = [
  "Code Mode is enabled. Prefer qdash_execute for bulk reads, statistics, filtering large results, and combining multiple read tools, even when a single call returns all the data. Use direct tools for small lookups.",
  "Find script-callable reads and signatures with qdash_search, then call them as `await tools.<name>(args)` in a read-only qdash_execute JavaScript sandbox. For example, compute median T1 over qdash_get_chip_metrics inside the script and return only the median and valid qubit count.",
  "Scripts can only read: writes, approvals, plan proposals, waits, figures, and raw API access stay direct tool calls. Every limit breach or failed call is reported as an error, never as empty or cut-short data.",
].join(" ");
const KNOWLEDGE =
  "After answering, proactively suggest one useful contribution from evidence already in view: a Forum draft for a new finding or reusable workflow (qdash-knowledge-sharing), or a read-only review for corroborated Forum lessons (qdash-knowledge-distillation). Skip routine results, ongoing troubleshooting, repeated or competing prompts. Suggestions stay in chat unless the user requests publication.";
const RESEARCH_INSIGHTS =
  "If missing workflow context would change the recommendation, use qdash-research-insights after finishing the task for one optional question. Choose at most one unsolicited question or suggestion per session across research insights, knowledge sharing, distillation and product feedback. Respect opt-outs. An answer never authorizes posting.";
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
  const skills = options.skills ?? [];
  const hasKnowledgeSkills = ["sharing", "distillation"].every((kind) =>
    skills.some(({ uri }) => uri === `qdash://skills/qdash-knowledge-${kind}`),
  );
  const overview = [
    DATA,
    options.enableWrites !== false ? WRITES : readOnly(enableFeedback),
    ...(options.enableCodeMode !== false ? [CODE_MODE] : []),
    ...(enableFeedback ? [FEEDBACK] : []),
    ...(hasKnowledgeSkills ? [KNOWLEDGE] : []),
    ...(skills.some(({ uri }) => uri === "qdash://skills/qdash-research-insights")
      ? [RESEARCH_INSIGHTS]
      : []),
    RESOURCES,
  ].join(" ");
  const guide = toolRoutingGuide(toolNames);
  return [
    identityLine(instanceIdentity(options)),
    overview,
    skillIndex(skills),
    guide ? `Tool routing (also at ${TOOL_ROUTING_GUIDE_URI}):\n${guide}` : null,
  ]
    .filter((section) => section !== null)
    .join("\n\n");
}

/** How the tools of one server instance reach QDash. */
export interface McpToolBinding {
  registerEvents?(server: McpServer): void;
  /** The connection every QDash request of a call uses; `signal`, when given, cancels them. */
  connect(signal?: AbortSignal): Promise<QDashConnection>;
  /** Applied to every text a result carries, so no credential leaves the server. */
  scrub(text: string): string;
  /** The QDash web UI address for links in results. */
  readonly webUrl?: string;
  /** The name of the QDash environment served, such as `staging`, shown to the client. */
  readonly environment?: string;
  /** The project the caller selected, shown to the client. */
  readonly projectId?: string;
  /** Where call outcomes are logged: facts about a call, never its arguments or result. */
  log(message: string): void;
  /**
   * Where the JSON line of a call goes (default `log`). It holds no secret but what the client's
   * name may, which `scrub` already removed: replacing text in the line would break its numbers.
   */
  logEvent?(line: string): void;
  /**
   * Log a JSON line per tool call, remember the session's latest calls, and report calls to
   * `usage` (default true).
   */
  readonly enableTelemetry?: boolean;
  /** Where tool calls are reported for QDash's usage counts; its creator closes it (usage.ts). */
  readonly usage?: Pick<UsageReporter, "record">;
  /** Whether this instance serves a whole client session, not a single request (default true). */
  readonly session?: boolean;
  /** How often a wait reports that it still waits (default 15 s). */
  readonly waitProgressMs?: number;
  /** How long the user has to answer an approval (default 10 minutes). */
  readonly approvalTimeoutMs?: number;
}

/** The SDK server's method, protected there, that refuses a task the server does not support. */
const TASK_SUPPORT_CHECK = "assertTaskHandlerCapability";

type ToolCallExtra = RequestHandlerExtra<ServerRequest, ServerNotification>;

/** Offer `catalog`'s tools on `mcp`, run as `binding`; every other name is refused. */
export function registerMcpTools(
  mcp: McpServer,
  catalog: RemoteToolCatalog,
  binding: McpToolBinding,
): void {
  const telemetry =
    binding.enableTelemetry !== false
      ? createToolCallTelemetry({
          log: (line) => (binding.logEvent ?? binding.log)(line),
          scrub: binding.scrub,
          clientName: () => mcp.server.getClientVersion()?.name,
          session: binding.session !== false,
          ...(binding.usage ? { usage: binding.usage } : {}),
        })
      : undefined;
  const feedback = createFeedbackSession(
    () => mcp.server.getClientVersion(),
    () => telemetry?.sessionContext(),
  );
  mcp.server.setRequestHandler(ListToolsRequestSchema, async () => {
    const hidden = catalog.enableFeedback && (await feedbackTurnedOff(binding.connect));
    return { tools: catalog.tools.filter(({ name }) => !(hidden && isFeedbackTool(name))) };
  });
  /**
   * Start recording a call of the tool the client named, if it is one of the server's, and settle
   * the project it works in, whether or not telemetry records it.
   */
  const startCall = async (requested: unknown, { authInfo, signal }: ToolCallExtra) => {
    const started = Date.now();
    // Tool names are the server's own or refused; arguments and results are never logged.
    const known = typeof requested === "string" && catalog.has(requested);
    // A refused call sends nothing to QDash, so only its count needs a project.
    const { connect, projectId } =
      known || (telemetry && binding.usage)
        ? await pinInvocation(binding.connect, { auth: authInfo, signal })
        : { connect: binding.connect, projectId: undefined };
    const name = known ? requested : REFUSED_TOOL;
    let failure: ToolCallErrorCode | undefined;
    let truncated: boolean | null = null;
    const observer: ToolCallObserver = {
      failed: (code) => {
        failure = code;
      },
      truncated: (value) => {
        truncated = value;
      },
      nested: (facts) => telemetry?.nestedCall(facts, { projectId }),
    };
    const ended = (result?: CallToolResult) => {
      const durationMs = Date.now() - started;
      if (!result || result.isError) failure ??= "internal_error";
      binding.log(`[qdash-mcp] tools/call ${name} ${failure ? "error" : "ok"} ${durationMs}ms`);
      if (!telemetry) return;
      telemetry.call(
        {
          tool: name,
          ...(failure ? { errorCode: failure } : {}),
          durationMs,
          responseBytes: result ? contentBytes(result) : 0,
          truncated: failure ? null : truncated,
        },
        // A report describes the calls that led to it, not itself.
        {
          remember: !(typeof requested === "string" && isFeedbackTool(requested)),
          projectId,
        },
      );
    };
    return { connect, observer, ended };
  };
  // The SDK refuses a call that asks for a task before any handler sees it. That check is made in
  // the handler instead, so the call is recorded and gets the same answer.
  const sdkCheck: unknown = Reflect.get(mcp.server, TASK_SUPPORT_CHECK);
  if (typeof sdkCheck !== "function") {
    throw new Error(`The MCP SDK's server has no ${TASK_SUPPORT_CHECK}`);
  }
  const assertTaskSupport = (method: string): void => {
    sdkCheck.call(mcp.server, method);
  };
  Object.defineProperty(mcp.server, TASK_SUPPORT_CHECK, {
    configurable: true,
    value: (method: string) => {
      if (method !== "tools/call") assertTaskSupport(method);
    },
  });
  // Registered below the SDK's `Server`, which answers a malformed call before any handler sees it.
  // The result needs none of that class's checks: the catalog builds it.
  const register = Protocol.prototype.setRequestHandler.bind(mcp.server) as (
    schema: typeof AnyToolCallSchema,
    handler: (request: unknown, extra: ToolCallExtra) => Promise<CallToolResult>,
  ) => void;
  register(AnyToolCallSchema, async (received, extra) => {
    const { params } = received as { params?: { name?: unknown } };
    const refuse = async () => {
      const { observer, ended } = await startCall(params?.name, extra);
      observer.failed("validation_error");
      ended();
    };
    if (isTaskAugmentedRequestParams(params) && params.task) {
      try {
        assertTaskSupport("tools/call");
      } catch (error) {
        await refuse();
        throw error;
      }
    }
    const parsed = CallToolRequestSchema.safeParse(received);
    if (!parsed.success) {
      await refuse();
      const problems = binding.scrub(parsed.error.message);
      throw new McpError(ErrorCode.InvalidParams, `Invalid tools/call request: ${problems}`);
    }
    const request = parsed.data;
    const { connect, observer, ended } = await startCall(request.params.name, extra);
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
    try {
      const result = await catalog.call(request.params.name, request.params.arguments, {
        connect,
        signal: extra.signal,
        ...(binding.webUrl ? { webUrl: binding.webUrl } : {}),
        scrub: binding.scrub,
        ...(approve ? { approve } : {}),
        feedback,
        observer,
        ...(onProgress ? { onProgress } : {}),
        ...(binding.waitProgressMs ? { waitProgressMs: binding.waitProgressMs } : {}),
      });
      ended(result);
      return result;
    } catch (error) {
      ended();
      throw error;
    }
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
        ...(binding.registerEvents ? { events: {} } : {}),
        tools: {},
        resources: {},
        prompts: {},
        extensions: {
          [SKILLS_EXTENSION]: {},
          ...(binding.registerEvents ? { "io.modelcontextprotocol/events": {} } : {}),
        },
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
  binding.registerEvents?.(mcp);
  registerSkillsExtension(mcp, resources);
  registerPrompts(mcp, binding.scrub);
  return mcp;
}
