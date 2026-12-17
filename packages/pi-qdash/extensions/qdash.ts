/**
 * The pi-qdash extension entry point. It installs the shared hooks, registers
 * every QDash tool module, and keeps the QDash context in step with tool calls
 * and sessions. Helpers live in `lib/`, domain tools in `tools/`.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

import { withAbort } from "./lib/connection/abort.js";
import { usesContextConnection } from "./lib/connection/connection.js";
import { installQDashGuidance } from "./lib/guidance/guidance-hook.js";
import { qdashWebUrl } from "./lib/render/links.js";
import { resolvePipelinePlanPreview } from "./lib/approval/pipeline-plan-preview.js";
import { installQcalHydration } from "./lib/qcal/qcal-hydration-hook.js";
import type { TaskKnowledgeLike } from "./lib/qcal/qcal-hydration.js";
import type { QDashConnection } from "./lib/connection/qdash-connection.js";
import {
  adoptContextFromToolInput,
  CONTEXT_ENTRY_TYPE,
  isQDashContextState,
  loadGlobalContext,
  qdashContext,
  setQDashContext,
} from "./lib/context/qdash-context.js";
import { createQDashContextSync } from "./lib/context/qdash-context-sync.js";
import { defaultChipId, makeClient } from "./lib/connection/qdash-client.js";
import { installQDashToolPolicy } from "./lib/scripts/script-policy.js";
import { installQDashWriteGate } from "./lib/approval/write-gate.js";
import { registerAgentLoopTools } from "./tools/agent-loop.js";
import { registerAgentSessionEndTool } from "./tools/agent-session-end.js";
import { registerAgentCandidateCommitTools, registerAgentSessionTools } from "./tools/agent-sessions.js";
import { registerCalibrationPipelineTools } from "./tools/calibration-pipeline.js";
import { registerCalibrationReportTools } from "./tools/calibration-reports.js";
import { registerCalibrationSessionTools } from "./tools/calibration-session.js";
import { registerChipAndWiringTools } from "./tools/chips-and-wiring.js";
import { registerQDashCommands } from "./tools/commands.js";
import { registerCurrentTimeTool } from "./tools/current-time.js";
import { registerExecutionAndResultTools } from "./tools/executions-and-results.js";
import { registerExecutionTriageTool } from "./tools/execution-triage.js";
import { registerFigureAndEvidenceTools } from "./tools/figures-and-evidence.js";
import { registerFlowAuthoringTools } from "./tools/flow-authoring.js";
import { registerForumTools } from "./tools/forum.js";
import { registerMetricScriptTools } from "./tools/metric-scripts.js";
import { registerPluginTools } from "./tools/plugin-tools.js";
import { registerQueryTools, registerRawGetTool } from "./tools/query.js";
import { registerReanalysisTools } from "./tools/reanalysis.js";
import { registerSourceCodeTools } from "./tools/source-code.js";
import { registerSubmitTriageReportTool } from "./tools/submit-triage-report.js";
import { notFound, registerTaskKnowledgeTool } from "./tools/task-knowledge.js";
import { registerTaskResultEvidenceTool } from "./tools/task-result-evidence.js";
import { registerTaskResultSummaryTool } from "./tools/task-result-summary.js";

/** QDash's knowledge response for a task as the configured user, for evaluation hydration. */
async function loadTaskKnowledge(taskName: string, signal?: AbortSignal): Promise<TaskKnowledgeLike | undefined> {
  const client = await makeClient({});
  try {
    return await withAbort(client.getTaskKnowledge(taskName), signal, `Task knowledge for ${taskName}`);
  } catch (error) {
    if (signal?.aborted) throw error;
    // No knowledge, or QDash unreachable: the evaluation runs on the model's context alone.
    if (!notFound(error))
      console.warn(
        `[pi-qdash] task knowledge for ${taskName} unavailable: ${error instanceof Error ? error.name : "error"}`,
      );
    return undefined;
  }
}

export default function qdashExtension(host: ExtensionAPI) {
  // Every tool registers through the policy: deferred loading, script data,
  // and model-only exposure for tools scripts must not reach.
  const pi = installQDashToolPolicy(host, { entry: import.meta.url });
  // The gate shows a stored plan as QDash returns it, fetched as the call's own connection.
  installQDashWriteGate(pi, {
    resolvePreview: async (_toolName, args) => {
      const client = await makeClient(args as { useEnv?: boolean; profile?: string; configPath?: string });
      return resolvePipelinePlanPreview(client.qdash.pipelines, args);
    },
  });
  installQDashGuidance(pi);
  installQcalHydration(pi, { loadTaskKnowledge });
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
    resolveChipId: async (client, params) =>
      params.chipId ??
      (usesContextConnection(params, qdashContext().profile) ? qdashContext().chipId : undefined) ??
      client.getDefaultChipId(),
  });
  registerAgentLoopTools(pi, { makeClient });
  registerPluginTools(pi, { makeClient });
  registerAgentSessionEndTool(pi, { makeClient });
  registerCalibrationPipelineTools(pi, {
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
  registerAgentCandidateCommitTools(pi);
  registerFigureAndEvidenceTools(pi);
  registerCalibrationReportTools(pi);
  registerRawGetTool(pi);

  const contextSync = createQDashContextSync(pi);
  const { persistContext, refreshContextUi, ensureActiveChip } = contextSync;

  pi.on("tool_result", async (event, ctx) => {
    if (event.isError || !event.toolName.startsWith("qdash_")) return;
    if (!adoptContextFromToolInput(event.input)) return;
    try {
      await ensureActiveChip();
    } catch {
      // Keep the selected profile visible even if QDash cannot resolve chips right now.
    }
    persistContext();
    if (ctx.hasUI) refreshContextUi(ctx);
  });

  registerQDashCommands(pi, contextSync);

  pi.on("session_start", async (_event, ctx) => {
    setQDashContext(loadGlobalContext());
    for (const entry of ctx.sessionManager.getEntries() as Array<{
      type?: string;
      customType?: string;
      data?: unknown;
    }>) {
      if (entry.type === "custom" && entry.customType === CONTEXT_ENTRY_TYPE && isQDashContextState(entry.data)) {
        setQDashContext({ ...entry.data });
      }
    }
    try {
      if (await ensureActiveChip()) persistContext();
    } catch {
      // Leave chip as auto when no QDash connection/profile is available at startup.
    }
    refreshContextUi(ctx);
  });
}
