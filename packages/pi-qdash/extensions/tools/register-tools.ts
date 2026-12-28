/**
 * Every pi-qdash tool, registered in the order pi lists them. The pi extension
 * (`../qdash.ts`) registers them through its policy-wrapped `pi`; another host,
 * such as the remote MCP server, collects the same definitions with
 * `collectQDashTools` and runs them in a connection scope
 * (`../lib/connection/connection-scope.ts`), so no host keeps its own copy of
 * a tool.
 */

import type {
  AgentToolResult,
  AgentToolUpdateCallback,
  ExtensionAPI,
  ExtensionToolContext,
  ToolAnnotations,
} from "@earendil-works/pi-coding-agent";
import type { TSchema } from "typebox";

import { usesContextConnection } from "../lib/connection/connection.js";
import { HOST_WRITE_APPROVAL_KEY, type HostWriteApproval } from "../lib/approval/write-approval.js";
import { runWithQDashAbortSignal } from "../lib/connection/connection-scope.js";
import { HOST_NAME_KEY } from "../lib/connection/host-model.js";
import { HOST_FEEDBACK_KEY, type FeedbackHost } from "../lib/forum/agent-feedback.js";
import { defaultChipId, makeClient } from "../lib/connection/qdash-client.js";
import type { QDashConnection } from "../lib/connection/qdash-connection.js";
import { qdashContext } from "../lib/context/qdash-context.js";
import { qdashWebUrl } from "../lib/render/links.js";
import { registerAgentLoopTools } from "./agent-loop.js";
import { registerAgentSessionEndTool } from "./agent-session-end.js";
import { registerAgentCandidateCommitTools, registerAgentSessionTools } from "./agent-sessions.js";
import { registerCalibrationRunTools } from "./calibration-run.js";
import { registerCalibrationReportTools } from "./calibration-reports.js";
import { registerCalibrationSessionTools } from "./calibration-session.js";
import { registerChipAndWiringTools } from "./chips-and-wiring.js";
import { registerCurrentTimeTool } from "./current-time.js";
import { registerExecutionAndResultTools } from "./executions-and-results.js";
import { registerExecutionTriageTool } from "./execution-triage.js";
import { registerFigureAndEvidenceTools } from "./figures-and-evidence.js";
import { registerFlowAuthoringTools } from "./flow-authoring.js";
import { registerFeedbackTool, registerForumTools } from "./forum.js";
import { registerMcpUsageTool } from "./mcp-usage.js";
import { registerMetricScriptTools } from "./metric-scripts.js";
import { registerPluginTools } from "./plugin-tools.js";
import { registerQueryTools, registerRawGetTool } from "./query.js";
import { registerReanalysisTools } from "./reanalysis.js";
import { registerSourceCodeTools } from "./source-code.js";
import { registerSubmitTriageReportTool } from "./submit-triage-report.js";
import { registerTaskKnowledgeTool } from "./task-knowledge.js";
import { registerTaskResultEvidenceTool } from "./task-result-evidence.js";
import { registerTaskResultSummaryTool } from "./task-result-summary.js";

/** What a host registers pi-qdash tools through. */
export type QDashToolRegistrar = Pick<ExtensionAPI, "registerTool">;

/**
 * The host-neutral part of a pi-qdash tool definition: what a host other than
 * pi offers and runs. Rendering and pi's exposure settings stay with pi.
 */
export interface QDashToolDefinition {
  readonly name: string;
  readonly label: string;
  readonly description: string;
  /** How to use the tool, as pi adds it to the system prompt; another host may show it too. */
  readonly promptGuidelines?: readonly string[];
  readonly parameters: TSchema;
  readonly outputSchema?: TSchema;
  readonly annotations?: ToolAnnotations;
  execute(
    toolCallId: string,
    params: Record<string, unknown>,
    signal: AbortSignal | undefined,
    onUpdate: AgentToolUpdateCallback<unknown> | undefined,
    ctx: ExtensionToolContext,
  ): Promise<AgentToolResult<unknown>>;
}

/**
 * Register every pi-qdash tool with `pi`, in the order pi lists them. `feedback: false` leaves
 * out `qdash_give_feedback`, for a deployment that turned it off.
 */
export function registerQDashTools(pi: QDashToolRegistrar, options: { feedback?: boolean } = {}): void {
  registerCurrentTimeTool(pi);
  registerTaskKnowledgeTool(pi, { makeClient });
  registerTaskResultEvidenceTool(pi, { makeClient });
  registerExecutionTriageTool(pi, { makeClient });
  registerSubmitTriageReportTool(pi);
  registerTaskResultSummaryTool(pi, {
    makeClient,
    contextChipId: (params) =>
      params.profile !== undefined && params.profile !== qdashContext().profile ? undefined : qdashContext().chipId,
  });
  registerSourceCodeTools(pi, { makeClient });
  registerReanalysisTools(pi, {
    makeClient,
    // The context's chip belongs to the context's connection; another profile, the
    // environment, or another config file resolves that connection's default chip.
    // Without a context chip there is nothing to match, and no config file is read.
    resolveChipId: async (client, params) => {
      const contextChip = qdashContext().chipId;
      return (
        params.chipId ??
        (contextChip !== undefined && usesContextConnection(params, qdashContext().profile)
          ? contextChip
          : undefined) ??
        client.getDefaultChipId()
      );
    },
  });
  registerAgentLoopTools(pi, { makeClient });
  registerPluginTools(pi, { makeClient });
  registerAgentSessionEndTool(pi, { makeClient });
  registerCalibrationRunTools(pi, {
    makeClient,
    resolveChipId: (client, chipId) => defaultChipId(client as QDashConnection, chipId),
  });
  registerCalibrationSessionTools(pi, {
    makeClient,
    resolveChipId: (client, chipId) => defaultChipId(client as QDashConnection, chipId),
  });
  registerFlowAuthoringTools(pi, {
    makeClient,
    resolveChipId: (client, chipId) => defaultChipId(client as QDashConnection, chipId),
    flowPageUrl: (client, name) => qdashWebUrl(client as QDashConnection, `/workflow/${encodeURIComponent(name)}`),
  });
  registerMetricScriptTools(pi, {
    makeClient,
    resolveChipId: (client, chipId) => defaultChipId(client as QDashConnection, chipId),
    pageUrl: (client, path) => qdashWebUrl(client as QDashConnection, path),
  });

  // Registration order is the tool order pi lists; keep it stable.
  registerQueryTools(pi);
  registerChipAndWiringTools(pi);
  registerExecutionAndResultTools(pi);
  registerAgentSessionTools(pi);
  registerForumTools(pi);
  if (options.feedback !== false) registerFeedbackTool(pi);
  registerMcpUsageTool(pi);
  registerAgentCandidateCommitTools(pi);
  registerFigureAndEvidenceTools(pi);
  registerCalibrationReportTools(pi);
  registerRawGetTool(pi);
}

/**
 * Run a collected tool outside pi. The tool gets an extension context with no
 * UI, session, model, or working directory: only `signal` and the host's name
 * (`HOST_NAME_KEY`, reported by tools that name their host). Only tools that
 * read nothing else from the context may run this way; a host checks that with
 * the tool policy before it offers a tool.
 *
 * `hostWriteApproval` passes an approval the host's own UI collected for this
 * one reviewed write (`HOST_WRITE_APPROVAL_KEY`); only host code sets it, never
 * a tool argument. `feedbackHost` gives `qdash_give_feedback` the client it
 * reports for, a way to ask the user, and the host's limit (`HOST_FEEDBACK_KEY`). `onUpdate` receives the partial
 * results a tool reports while it runs.
 */
export function runHeadlessQDashTool(
  tool: QDashToolDefinition,
  toolCallId: string,
  params: Record<string, unknown>,
  options: {
    signal?: AbortSignal;
    hostName: string;
    hostWriteApproval?: HostWriteApproval;
    feedbackHost?: FeedbackHost;
    onUpdate?: AgentToolUpdateCallback<unknown>;
  },
): Promise<AgentToolResult<unknown>> {
  const context: Partial<ExtensionToolContext> = { hasUI: false, mode: "json", signal: options.signal };
  Object.assign(context, {
    [HOST_NAME_KEY]: options.hostName,
    ...(options.hostWriteApproval ? { [HOST_WRITE_APPROVAL_KEY]: options.hostWriteApproval } : {}),
    ...(options.feedbackHost ? { [HOST_FEEDBACK_KEY]: options.feedbackHost } : {}),
  });
  // Every QDash request of the call carries the signal, so cancelling it aborts them in flight.
  return runWithQDashAbortSignal(options.signal, () =>
    tool.execute(toolCallId, params, options.signal, options.onUpdate, context as ExtensionToolContext),
  );
}

/**
 * Every pi-qdash tool definition by name, without a pi host: no hooks, approval
 * gate, guidance, or tool policy are installed. A host that runs them decides
 * which it offers (see `../lib/policy/tool-policy.ts`) and enforces that itself.
 */
export function collectQDashTools(): ReadonlyMap<string, QDashToolDefinition> {
  const tools = new Map<string, QDashToolDefinition>();
  registerQDashTools({
    registerTool(tool) {
      if (tools.has(tool.name)) throw new Error(`pi-qdash registers ${tool.name} twice`);
      tools.set(tool.name, tool);
    },
  });
  return tools;
}
