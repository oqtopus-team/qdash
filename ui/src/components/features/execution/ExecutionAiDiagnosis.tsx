"use client";

import { Bot, FileText, MessageSquare } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";
import { Fragment, useState } from "react";

import { useGetAgentConfig } from "@/client/agent/agent";
import { useGetExecutionTriage } from "@/client/execution/execution";
import { MarkdownContent } from "@/components/ui/MarkdownContent";
import { QubitTile } from "@/components/ui/QubitTile";
import { useAuth } from "@/contexts/AuthContext";
import { useOptionalChatDock } from "@/contexts/ChatDockContext";
import { isExecutionTerminal } from "@/lib/executionStatus";
import { formatDateTime } from "@/lib/utils/datetime";
import type { ExecutionTriageResponse } from "@/schemas";

import {
  EXECUTION_TRIAGE_POLL_MS,
  EXECUTION_TRIAGE_STATUS,
  anyExecutionTriageActive,
  executionDiagnosisHref,
  executionTriageActive,
  executionTriageScopeLabel,
  executionTriageStatus,
  diagnosisTokensLabel,
  diagnosisUsageDetail,
  formatDiagnosisDuration,
  provenanceLabel,
} from "./executionTriageDisplay";
import { DiagnosisEvidence } from "./ExecutionDiagnosisEvidence";
import { ExecutionDiagnosisRequestModal } from "./ExecutionDiagnosisRequestModal";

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

/** The model name of a recorded `provider/name`; names may hold slashes themselves. */
function modelName(model: string): string {
  const slash = model.indexOf("/");
  return slash === -1 ? model : model.slice(slash + 1);
}

/**
 * What a diagnosis ran with and what it cost, as recorded: the Agent model, its thinking level,
 * the evaluation model its qcal_evaluate calls used, whether it read provenance, how long its
 * turn ran, and its tokens (by kind and cost in the tooltip).
 */
export function DiagnosisModelMeta({ triage }: { triage: ExecutionTriageResponse }) {
  const model = triage.model ?? null;
  const thinking = triage.thinking ?? null;
  const evaluationModel = triage.evaluation_model ?? null;
  const provenance = provenanceLabel(triage);
  const duration = formatDiagnosisDuration(triage.duration_ms);
  const usage = triage.usage ?? null;
  const parts: Array<{ key: string; text: string; title?: string }> = [];
  if (model) parts.push({ key: "model", text: modelName(model), title: `Agent model: ${model}` });
  if (thinking) parts.push({ key: "thinking", text: `thinking ${thinking}` });
  if (evaluationModel) {
    parts.push({
      key: "eval",
      text: `eval ${modelName(evaluationModel)}`,
      title: `Evaluation model: ${evaluationModel}`,
    });
  }
  if (provenance) parts.push({ key: "provenance", text: provenance });
  if (duration) parts.push({ key: "duration", text: duration, title: "Agent turn duration" });
  if (usage) {
    parts.push({
      key: "usage",
      text: diagnosisTokensLabel(usage),
      title: diagnosisUsageDetail(usage),
    });
  }
  if (parts.length === 0) return null;
  return (
    <span className="font-mono text-xs text-base-content/60" data-testid="diagnosis-model">
      {parts.map((part, index) => (
        <Fragment key={part.key}>
          {index > 0 ? " · " : null}
          <span title={part.title} data-testid={`diagnosis-meta-${part.key}`}>
            {part.text}
          </span>
        </Fragment>
      ))}
    </span>
  );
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

/** The link to a diagnosis's own report page. */
export function DiagnosisReportLink({ triage }: { triage: ExecutionTriageResponse }) {
  return (
    <AppLink href={executionDiagnosisHref(triage.evaluation_id)} className="btn btn-ghost btn-xs">
      <FileText data-icon="inline-start" aria-hidden="true" />
      Open report
    </AppLink>
  );
}

/**
 * The diagnosis's error, the task results it cites with their figures, and the Agent's report
 * (the Triage Summary and its Detailed Findings). `onSelectTask` opens a cited task result.
 */
export function DiagnosisBody({
  triage,
  onSelectTask,
}: {
  triage: ExecutionTriageResponse;
  onSelectTask?: (taskId: string) => void;
}) {
  const evidence = triage.evidence_tasks ?? [];
  return (
    <>
      {triage.error ? <p className="text-xs text-error">{triage.error}</p> : null}
      {evidence.length > 0 ? (
        <div className="flex flex-col gap-1">
          <h3 className="text-xs font-medium text-base-content/70">Cited tasks &amp; figures</h3>
          <DiagnosisEvidence tasks={evidence} onSelectTask={onSelectTask} />
        </div>
      ) : null}
      {triage.summary ? (
        <div className="max-h-[32rem] overflow-auto rounded-box bg-base-200 px-3 py-2 text-sm">
          <MarkdownContent content={triage.summary} />
        </div>
      ) : null}
    </>
  );
}

/** Every diagnosis of the execution, newest first, each linked to its report. */
function DiagnosisHistory({ evaluations }: { evaluations: ExecutionTriageResponse[] }) {
  return (
    <details className="group text-xs">
      <summary className="cursor-pointer text-base-content/70">
        All diagnoses ({evaluations.length})
      </summary>
      <ul className="mt-2 flex flex-col gap-1" aria-label="All diagnoses of this execution">
        {evaluations.map((item) => (
          <li
            key={item.evaluation_id}
            className="flex flex-wrap items-center gap-2 rounded-md border border-base-300 px-2 py-1"
          >
            <ExecutionTriageStatusBadge triage={item} />
            <span className="badge badge-outline badge-sm">{executionTriageScopeLabel(item)}</span>
            <DiagnosisModelMeta triage={item} />
            <span className="text-base-content/60">{formatDateTime(item.requested_at)}</span>
            <AppLink
              href={executionDiagnosisHref(item.evaluation_id)}
              className="link link-hover ml-auto"
              aria-label={`Open report ${item.evaluation_id}`}
            >
              Open report
            </AppLink>
          </li>
        ))}
      </ul>
    </details>
  );
}

/**
 * A compact read-only AI diagnosis row of the whole execution: a way to start one once the
 * execution ended, and the newest one's status, flagged qubits, what it ran with, and links to
 * its report and chat. The report itself lives on its own page so the execution page stays
 * short. The Agent reads results and figures only; it never runs a task. Renders nothing while
 * the Agent is off and the execution has no diagnosis, and nothing for an execution still
 * running that has none.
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
  const [requesting, setRequesting] = useState(false);
  const latest = data?.data?.latest ?? null;
  const evaluations = data?.data?.evaluations ?? [];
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
        {latest ? <DiagnosisModelMeta triage={latest} /> : null}
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {latest ? <DiagnosisReportLink triage={latest} /> : null}
          {latest ? <DiagnosisChatLink triage={latest} /> : null}
          {canStart ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setRequesting(true)}
              title="The Agent reads the failed and warned results; it never runs a task"
            >
              <Bot data-icon="inline-start" aria-hidden="true" />
              {latest ? "Diagnose again" : "AI Diagnosis"}
            </button>
          ) : null}
        </span>
      </div>
      {latest?.error ? <p className="text-xs text-error">{latest.error}</p> : null}
      {latest ? null : (
        <p className="text-xs text-base-content/60">
          The Agent reviews this execution&apos;s failed and warned task results, reading results
          and figures without running any task.
        </p>
      )}
      {evaluations.length > 1 ? <DiagnosisHistory evaluations={evaluations} /> : null}
      <ExecutionDiagnosisRequestModal
        isOpen={requesting}
        onClose={() => setRequesting(false)}
        executionId={executionId}
        scopeLabel="Whole execution"
      />
    </section>
  );
}
