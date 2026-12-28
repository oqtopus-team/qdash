/**
 * The pi-qdash extension entry point. It installs the shared hooks, registers
 * every QDash tool module, and keeps the QDash context in step with tool calls
 * and sessions. Helpers live in `lib/`, domain tools in `tools/`.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

import { withAbort } from "./lib/connection/abort.js";
import { installQDashGuidance } from "./lib/guidance/guidance-hook.js";
import { resolveCalibrationPlanPreview } from "./lib/approval/calibration-plan-preview.js";
import { feedbackByEnv } from "./lib/forum/agent-feedback.js";
import { installQcalHydration } from "./lib/qcal/qcal-hydration-hook.js";
import type { TaskKnowledgeLike } from "./lib/qcal/qcal-hydration.js";
import {
  adoptContextFromToolInput,
  CONTEXT_ENTRY_TYPE,
  isQDashContextState,
  loadGlobalContext,
  setQDashContext,
} from "./lib/context/qdash-context.js";
import { createQDashContextSync } from "./lib/context/qdash-context-sync.js";
import { makeClient } from "./lib/connection/qdash-client.js";
import { installQDashToolPolicy } from "./lib/scripts/script-policy.js";
import { installQDashWriteGate } from "./lib/approval/write-gate.js";
import { registerQDashCommands } from "./tools/commands.js";
import { notFound } from "./tools/task-knowledge.js";
import { registerQDashTools } from "./tools/register-tools.js";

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
      return resolveCalibrationPlanPreview(client.qdash.calibrationRuns, args);
    },
  });
  installQDashGuidance(pi);
  installQcalHydration(pi, { loadTaskKnowledge });
  registerQDashTools(pi, { feedback: feedbackByEnv(process.env) });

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
