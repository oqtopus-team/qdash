"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Bot, MessageSquare } from "lucide-react";

import { useGetAgentConfig } from "@/client/agent/agent";
import {
  getGetExecutionTriageQueryKey,
  useGetExecutionTriage,
  useTriageExecution,
} from "@/client/execution/execution";
import { MarkdownContent } from "@/components/ui/MarkdownContent";
import { QubitTile } from "@/components/ui/QubitTile";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/contexts/AuthContext";
import { useOptionalChatDock } from "@/contexts/ChatDockContext";
import { isExecutionTerminal } from "@/lib/executionStatus";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type { ExecutionTriageResponse, TriageExecutionBody } from "@/schemas";

import {
  EXECUTION_TRIAGE_POLL_MS,
  EXECUTION_TRIAGE_STATUS,
  anyExecutionTriageActive,
  executionTriageActive,
  executionTriageStatus,
} from "./executionTriageDisplay";

/** Whether the server runs the Agent, which every AI diagnosis needs. */
export function useAgentEnabled(): boolean {
  const { data } = useGetAgentConfig();
  return data?.data?.enabled === true;
}

/**
 * The diagnoses of one execution, polled while any of them may still change. The execution
 * page and its task modal read the same query, so a diagnosis started in one shows in both.
 */
export function useExecutionTriages(executionId: string, enabled: boolean) {
  return useGetExecutionTriage(executionId, {
    query: {
      enabled,
      refetchInterval: (query) =>
        anyExecutionTriageActive(query.state.data?.data) ? EXECUTION_TRIAGE_POLL_MS : false,
    },
  });
}

/** Starts a read-only diagnosis of the execution, or of one qubit or task result of it. */
export function useStartExecutionTriage(executionId: string) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const mutation = useTriageExecution();
  const start = (scope?: TriageExecutionBody) =>
    mutation.mutate(
      { executionId, data: scope },
      {
        onSuccess: (response) => {
          toast.success(
            response.data.status === "skipped_clean"
              ? "Nothing to diagnose: no failed or warned task results"
              : "AI diagnosis started",
          );
        },
        onError: (error) => {
          toast.error(getApiErrorMessage(error, "The AI diagnosis could not be started"));
        },
        onSettled: () => {
          void queryClient.invalidateQueries({
            queryKey: getGetExecutionTriageQueryKey(executionId),
          });
        },
      },
    );
  return { start, isPending: mutation.isPending };
}

export function ExecutionTriageStatusBadge({ triage }: { triage: ExecutionTriageResponse }) {
  const style = EXECUTION_TRIAGE_STATUS[executionTriageStatus(triage)];
  return (
    <span className={`badge badge-soft badge-sm ${style.badge}`}>
      {executionTriageActive(triage) ? (
        <span className="loading loading-spinner loading-xs" aria-hidden="true" />
      ) : null}
      {style.label}
    </span>
  );
}

/**
 * The way to the Agent chat a diagnosis ran in. The chat belongs to the user who started the
 * diagnosis, so only they get a button that opens it; others see whose chat it is.
 */
export function DiagnosisChatLink({ triage }: { triage: ExecutionTriageResponse }) {
  const dock = useOptionalChatDock();
  const { username } = useAuth();
  const chatId = triage.chat_session_id ?? null;
  if (!chatId) return null;
  if (username === triage.triggered_by && dock) {
    return (
      <button
        type="button"
        className="btn btn-ghost btn-xs"
        onClick={() => dock.openMiniChatForSession(chatId)}
      >
        <MessageSquare data-icon="inline-start" aria-hidden="true" />
        Open chat
      </button>
    );
  }
  return <span className="text-xs text-base-content/60">Chat of {triage.triggered_by}</span>;
}

function FlaggedQubits({ triage }: { triage: ExecutionTriageResponse }) {
  const flagged = triage.flagged_qids ?? [];
  if (flagged.length === 0) return null;
  return (
    <span className="flex flex-wrap items-center gap-1 text-xs text-base-content/60">
      {triage.flagged_count ?? flagged.length} flagged on
      {flagged.map((qid) => (
        <QubitTile key={qid} qid={qid} />
      ))}
    </span>
  );
}

/** The diagnosis's error and the Agent's summary table, when it has them. */
export function DiagnosisBody({ triage }: { triage: ExecutionTriageResponse }) {
  return (
    <>
      {triage.error ? <p className="text-xs text-error">{triage.error}</p> : null}
      {triage.summary ? (
        <div className="max-h-72 overflow-auto rounded-box bg-base-200 px-3 py-2 text-xs">
          <MarkdownContent content={triage.summary} />
        </div>
      ) : null}
    </>
  );
}

/**
 * A read-only AI diagnosis of the whole execution: a way to start one once the execution
 * ended, and the newest one's status, flagged qubits, and summary. The Agent reads results and
 * figures only; it never runs a task. Renders nothing while the Agent is off and the execution
 * has no diagnosis, and nothing for an execution still running that has none.
 */
export function ExecutionAiDiagnosisPanel({
  executionId,
  executionStatus,
}: {
  executionId: string;
  executionStatus?: string | null;
}) {
  const agentEnabled = useAgentEnabled();
  const { data } = useExecutionTriages(executionId, true);
  const { start, isPending } = useStartExecutionTriage(executionId);
  const latest = data?.data?.latest ?? null;
  const ended = isExecutionTerminal(executionStatus);
  const canStart = agentEnabled && ended && !executionTriageActive(latest);
  if (!latest && !canStart) return null;

  return (
    <section
      className="flex flex-col gap-2 rounded-lg border border-base-300 bg-base-100 p-3"
      aria-labelledby="execution-ai-diagnosis-heading"
      data-testid="execution-ai-diagnosis"
    >
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <h2 id="execution-ai-diagnosis-heading" className="font-medium">
          AI Diagnosis
        </h2>
        <span className="badge badge-ghost badge-sm">Read-only</span>
        {latest ? <ExecutionTriageStatusBadge triage={latest} /> : null}
        {latest ? <FlaggedQubits triage={latest} /> : null}
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {latest ? <DiagnosisChatLink triage={latest} /> : null}
          {canStart ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={isPending}
              onClick={() => start()}
              title="The Agent reads the failed and warned results; it never runs a task"
            >
              <Bot data-icon="inline-start" aria-hidden="true" />
              {latest ? "Diagnose again" : "AI Diagnosis"}
            </button>
          ) : null}
        </span>
      </div>
      {latest ? (
        <DiagnosisBody triage={latest} />
      ) : (
        <p className="text-xs text-base-content/60">
          The Agent reviews this execution&apos;s failed and warned task results, reading results
          and figures without running any task.
        </p>
      )}
    </section>
  );
}
