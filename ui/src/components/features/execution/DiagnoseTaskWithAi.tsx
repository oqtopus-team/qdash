"use client";

import { Bot } from "lucide-react";

import { isExecutionTerminal } from "@/lib/executionStatus";

import {
  DiagnosisBody,
  DiagnosisChatLink,
  ExecutionTriageStatusBadge,
  useAgentEnabled,
  useExecutionTriages,
  useStartExecutionTriage,
} from "./ExecutionAiDiagnosis";
import { executionTriageActive, latestScopedTriage } from "./executionTriageDisplay";

/**
 * A read-only AI diagnosis of one task result of an execution, for a result that failed or
 * reported warnings: a button that starts one, and the newest one's status, chat, and summary.
 * Renders nothing while the Agent is off, while the execution still runs (the API refuses to
 * diagnose it until it ended), or for a result with nothing to diagnose.
 */
export function DiagnoseTaskWithAi({
  executionId,
  qid,
  taskId,
  flagged,
  executionStatus,
}: {
  executionId: string;
  qid: string;
  taskId: string;
  /** Whether the result failed or reported warnings. */
  flagged: boolean;
  /** The execution's status; only an execution that ended can be diagnosed. */
  executionStatus?: string | null;
}) {
  const agentEnabled = useAgentEnabled();
  const visible = agentEnabled && flagged && isExecutionTerminal(executionStatus);
  const { data } = useExecutionTriages(executionId, visible);
  const { start, isPending } = useStartExecutionTriage(executionId);
  if (!visible) return null;

  const latest = latestScopedTriage(data?.data, qid, taskId);
  const active = executionTriageActive(latest);
  return (
    <div
      className="mt-2 flex flex-col gap-2 rounded-lg border border-base-300 p-3"
      data-testid="task-ai-diagnosis"
    >
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-medium">AI Diagnosis</span>
        <span className="badge badge-ghost badge-sm">Read-only</span>
        {latest ? <ExecutionTriageStatusBadge triage={latest} /> : null}
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {latest ? <DiagnosisChatLink triage={latest} /> : null}
          <button
            type="button"
            className="btn btn-xs"
            disabled={isPending || active}
            onClick={() => start({ qid, task_id: taskId })}
          >
            <Bot data-icon="inline-start" aria-hidden="true" />
            {latest ? "Diagnose again" : "Diagnose with AI"}
          </button>
        </span>
      </div>
      {latest ? <DiagnosisBody triage={latest} /> : null}
    </div>
  );
}
