import { useId } from "react";

import { Bot, MessageSquare } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";
import { toast } from "sonner";

import { useTriageCalibrationSessionRun } from "@/client/calibration-session/calibration-session";
import { projectRequest } from "@/features/agent-session/useLinkedProject";
import { sessionAuditHref } from "@/features/execution/agentSessionDisplay";
import { MarkdownContent } from "@/components/ui/MarkdownContent";
import { useOptionalChatDock } from "@/contexts/ChatDockContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type { CalibrationRunResponse, RunTriageState, RunTriageStatus } from "@/schemas";

const STATUS_STYLE: Record<RunTriageStatus, { label: string; badge: string }> = {
  pending: { label: "Waits for the run to end", badge: "badge-ghost" },
  evaluating_gate: { label: "Checking results", badge: "badge-info" },
  skipped_clean: { label: "Nothing to triage", badge: "badge-success" },
  running: { label: "Agent is triaging", badge: "badge-info" },
  completed: { label: "Triaged", badge: "badge-success" },
  failed: { label: "Triage failed", badge: "badge-error" },
};

const ACTIVE: ReadonlySet<RunTriageStatus> = new Set(["pending", "evaluating_gate", "running"]);
const ENDED_FLOW = new Set(["completed", "failed"]);

/**
 * Whether a triage may still change, so the page keeps reading the session: a pending one waits
 * for the sweep to claim it once its run ends, even after the session closed.
 */
export function triageActive(triage: RunTriageState | null | undefined): boolean {
  return triage?.status !== undefined && ACTIVE.has(triage.status);
}

/**
 * Whether the whole flow run ended completed or failed, as Prefect reported it. A failed step
 * (`run_progress.status`) says nothing about the steps after it, so it never counts.
 */
function runEnded(run: CalibrationRunResponse): boolean {
  if (run.dispatch_status !== "dispatched") return false;
  return ENDED_FLOW.has(run.flow_end_state ?? "");
}

/** A run's post-run Agent triage, and a way to start one on a run that ended. */
export function RunTriagePanel({
  run,
  projectId,
  username,
  agentEnabled,
  onChanged,
}: {
  run: CalibrationRunResponse;
  projectId: string | null;
  username: string | null | undefined;
  agentEnabled: boolean;
  onChanged: () => void;
}) {
  const dock = useOptionalChatDock();
  const agent = useFeatureAvailability("agent_runtime");
  const reasonId = useId();
  const trigger = useTriageCalibrationSessionRun({
    request: projectId ? projectRequest(projectId) : undefined,
  });
  const triage = run.triage ?? null;
  const status: RunTriageStatus = triage?.status ?? "pending";
  const canStart =
    agentEnabled && projectId !== null && runEnded(run) && (!triage || !ACTIVE.has(status));
  if (!triage && !canStart) return null;

  const start = () =>
    trigger.mutate(
      { calibrationSessionId: run.calibration_session_id, runId: run.run_id },
      {
        onSuccess: () => {
          toast.success("Agent triage started");
          onChanged();
        },
        onError: (error) => {
          toast.error(getApiErrorMessage(error, "The triage could not be started"));
          onChanged();
        },
      },
    );

  const style = STATUS_STYLE[status];
  const flagged = triage?.flagged_qids ?? [];
  const chatId = triage?.chat_session_id ?? null;
  const ownChat = chatId !== null && username === triage?.triggered_by;
  return (
    <div
      className="flex flex-col gap-1.5 border-t border-base-300/60 pt-2"
      data-testid="run-triage"
    >
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-medium text-base-content/75">Agent Triage</span>
        {triage ? (
          <>
            <span className={`badge badge-soft badge-sm ${style.badge}`}>{style.label}</span>
            <span className="text-base-content/60">
              {triage.config.mode === "auto_recover" ? "Auto-Recover" : "Read-only"}
            </span>
            {flagged.length > 0 ? (
              <span className="text-base-content/60">
                {triage.flagged_count} flagged on {flagged.join(", ")}
              </span>
            ) : null}
          </>
        ) : null}
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {chatId && ownChat && dock ? (
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={() => dock.openMiniChatForSession(chatId)}
            >
              <MessageSquare data-icon="inline-start" aria-hidden="true" />
              Open triage chat
            </button>
          ) : null}
          {chatId && !ownChat && triage?.triggered_by ? (
            <span className="text-base-content/60">Chat of {triage.triggered_by}</span>
          ) : null}
          {triage?.agent_session_id ? (
            <AppLink
              href={sessionAuditHref(triage.agent_session_id, projectId)}
              className="link link-hover"
            >
              Agent session
            </AppLink>
          ) : null}
          {canStart ? (
            <button
              type="button"
              className="btn btn-xs"
              disabled={trigger.isPending || !agent.available}
              aria-describedby={agent.available ? undefined : reasonId}
              onClick={start}
            >
              <Bot data-icon="inline-start" aria-hidden="true" />
              {triage ? "Triage again" : "Run Triage"}
            </button>
          ) : null}
        </span>
      </div>
      {canStart && !agent.available ? (
        <p id={reasonId} className="text-[11px] text-base-content/50">
          {agent.reason}
        </p>
      ) : null}
      {triage?.error ? <p className="text-xs text-error">{triage.error}</p> : null}
      {triage?.summary ? (
        <div className="max-h-64 overflow-auto rounded-box bg-base-200 px-3 py-2 text-xs">
          <MarkdownContent content={triage.summary} />
        </div>
      ) : null}
    </div>
  );
}
