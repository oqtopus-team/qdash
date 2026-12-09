"use client";

import { Bot, ExternalLink, XCircle } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";
import { useNavigate } from "@tanstack/react-router";
import { type ReactNode, useState } from "react";

import { useGetExecutionDiagnosis } from "@/client/evaluation/evaluation";
import {
  DiagnosisChatLink,
  DiagnosisModelMeta,
  ExecutionTriageStatusBadge,
  useAgentEnabled,
} from "@/components/features/execution/ExecutionAiDiagnosis";
import {
  DiagnosisBundleDownloadButton,
  DiagnosisEvidenceBundle,
} from "@/components/features/evaluations/ExecutionDiagnosisEvidenceBundle";
import { DiagnosisEvidence } from "@/components/features/execution/ExecutionDiagnosisEvidence";
import { ExecutionDiagnosisRequestModal } from "@/components/features/execution/ExecutionDiagnosisRequestModal";
import {
  EXECUTION_TRIAGE_POLL_MS,
  diagnosisTokensLabel,
  diagnosisUsageDetail,
  executionDiagnosisHref,
  executionTriageActive,
  executionTriageScopeLabel,
  executionTriageStatus,
  formatCostUsd,
  formatDiagnosisDuration,
  qubitPageHref,
  taskResultHref,
} from "@/components/features/execution/executionTriageDisplay";
import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { MarkdownContent } from "@/components/ui/MarkdownContent";
import { PageContainer } from "@/components/ui/PageContainer";
import { QubitTile } from "@/components/ui/QubitTile";
import { useProject } from "@/contexts/ProjectContext";
import { executionDetailHref } from "@/lib/executionArea";
import { formatDateTime } from "@/lib/utils/datetime";

const EVALUATIONS_HREF = "/evaluations?scope=executions";

/** A qubit tile linked to its qubit page; a coupling, which has none, stays a plain tile. */
function LinkedQubit({ chipId, qid }: { chipId: string; qid: string }) {
  const href = qubitPageHref(chipId, qid);
  if (!href) return <QubitTile qid={qid} />;
  return (
    <AppLink href={href} aria-label={`Open qubit ${qid}`} className="rounded hover:opacity-80">
      <QubitTile qid={qid} />
    </AppLink>
  );
}

/** What the diagnosis covered, linked to that task result or qubit when it is one. */
function ScopeBadge({
  chipId,
  qid,
  taskId,
  label,
}: {
  chipId: string;
  qid: string | null;
  taskId: string | null;
  label: string;
}) {
  const href = taskId ? taskResultHref(taskId) : qid ? qubitPageHref(chipId, qid) : null;
  if (!href) return <span className="badge badge-outline badge-sm">{label}</span>;
  return (
    <AppLink href={href} className="badge badge-outline badge-sm link-hover">
      {label}
    </AppLink>
  );
}

function Stat({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-base-content/50">{label}</dt>
      <dd className="mt-1 truncate text-sm">{value}</dd>
    </div>
  );
}

function Breadcrumbs({
  executionHref,
  executionLabel,
  evaluationId,
}: {
  executionHref?: string;
  executionLabel?: string;
  evaluationId: string;
}) {
  return (
    <nav aria-label="Breadcrumb" className="breadcrumbs max-w-full py-0 text-sm">
      <ul>
        <li>
          <AppLink href={EVALUATIONS_HREF}>AI Evaluations</AppLink>
        </li>
        {executionHref && executionLabel ? (
          <li className="min-w-0">
            <AppLink
              href={executionHref}
              className="inline-block max-w-[16rem] truncate align-bottom"
            >
              {executionLabel}
            </AppLink>
          </li>
        ) : null}
        <li className="min-w-0">
          <span className="truncate font-mono" aria-current="page">
            {evaluationId}
          </span>
        </li>
      </ul>
    </nav>
  );
}

/**
 * The report of one read-only AI diagnosis of an execution: its status, model, and scope, the
 * task results it cites with their figures, the evidence its Agent turn worked from, and the
 * Agent's full report.
 */
export function ExecutionDiagnosisDetailPageContent({ evaluationId }: { evaluationId: string }) {
  const { projectId } = useProject();
  const navigate = useNavigate();
  const agentEnabled = useAgentEnabled();
  const [requesting, setRequesting] = useState(false);
  const {
    data: response,
    isLoading,
    isError,
  } = useGetExecutionDiagnosis(evaluationId, {
    query: {
      refetchInterval: (query) =>
        executionTriageActive(query.state.data?.data) ? EXECUTION_TRIAGE_POLL_MS : false,
    },
  });
  const triage = response?.data;

  if (isLoading) {
    return (
      <PageContainer maxWidth>
        <div className="flex justify-center py-16">
          <span className="loading loading-spinner loading-lg" />
        </div>
      </PageContainer>
    );
  }

  if (isError || !triage) {
    return (
      <PageContainer maxWidth>
        <Breadcrumbs evaluationId={evaluationId} />
        <h1 className="mt-2 mb-6 text-xl font-medium">AI Diagnosis</h1>
        <div role="alert" className="alert alert-error">
          <XCircle className="h-5 w-5" aria-hidden="true" />
          <span>Failed to load this diagnosis.</span>
        </div>
      </PageContainer>
    );
  }

  const executionHref = executionDetailHref(triage.chip_id, triage.execution_id, projectId);
  const executionLabel = triage.execution_name || triage.execution_id;
  const scopeLabel = executionTriageScopeLabel(triage);
  const evidence = triage.evidence_tasks ?? [];
  const canDiagnoseAgain = agentEnabled && !executionTriageActive(triage);

  return (
    <PageContainer maxWidth>
      <Breadcrumbs
        executionHref={executionHref}
        executionLabel={executionLabel}
        evaluationId={triage.evaluation_id}
      />
      <div className="mt-2 mb-6 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="truncate text-xl font-medium">AI Diagnosis · {executionLabel}</h1>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
            <ExecutionTriageStatusBadge triage={triage} />
            <span className="badge badge-ghost badge-sm">Read-only</span>
            <ScopeBadge
              chipId={triage.chip_id}
              qid={triage.qid ?? null}
              taskId={triage.task_id ?? null}
              label={scopeLabel}
            />
            <DiagnosisModelMeta triage={triage} />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <AppLink href={executionHref} className="btn btn-ghost btn-sm">
            <ExternalLink data-icon="inline-start" aria-hidden="true" />
            Open execution
          </AppLink>
          <DiagnosisChatLink triage={triage} />
          <DiagnosisBundleDownloadButton
            evaluationId={triage.evaluation_id}
            executionId={triage.execution_id}
          />
          <CopyLinkButton />
          {canDiagnoseAgain ? (
            <button type="button" className="btn btn-sm" onClick={() => setRequesting(true)}>
              <Bot data-icon="inline-start" aria-hidden="true" />
              Diagnose again
            </button>
          ) : null}
        </div>
      </div>

      <dl className="mb-6 grid grid-cols-2 gap-4 rounded-lg border border-base-300 bg-base-100 p-4 md:grid-cols-4">
        <Stat label="Model" value={<span className="font-mono">{triage.model ?? "-"}</span>} />
        <Stat label="Thinking" value={triage.thinking ?? "Auto"} />
        <Stat
          label="Evaluation model"
          value={<span className="font-mono">{triage.evaluation_model ?? "-"}</span>}
        />
        <Stat
          label="Provenance"
          value={triage.include_provenance == null ? "-" : triage.include_provenance ? "On" : "Off"}
        />
        <Stat label="Duration" value={formatDiagnosisDuration(triage.duration_ms) ?? "-"} />
        <Stat
          label="Tokens"
          value={
            triage.usage ? (
              <span className="font-mono" title={diagnosisUsageDetail(triage.usage)}>
                {diagnosisTokensLabel(triage.usage)}
              </span>
            ) : (
              "-"
            )
          }
        />
        <Stat
          label="Cost"
          value={triage.usage?.cost_usd != null ? formatCostUsd(triage.usage.cost_usd) : "-"}
        />
        <Stat
          label="Execution"
          value={
            <AppLink href={executionHref} className="link link-hover font-mono">
              {triage.execution_id}
            </AppLink>
          }
        />
        <Stat label="Chip" value={triage.chip_id} />
        <Stat label="Triggered by" value={triage.triggered_by} />
        <Stat label="Requested" value={formatDateTime(triage.requested_at)} />
        <Stat label="Started" value={triage.started_at ? formatDateTime(triage.started_at) : "-"} />
        <Stat
          label="Completed"
          value={triage.completed_at ? formatDateTime(triage.completed_at) : "-"}
        />
        <Stat
          label="Flagged"
          value={
            (triage.flagged_qids ?? []).length > 0 ? (
              <span className="flex flex-wrap gap-1">
                {(triage.flagged_qids ?? []).map((qid) => (
                  <LinkedQubit key={qid} chipId={triage.chip_id} qid={qid} />
                ))}
              </span>
            ) : (
              "None"
            )
          }
        />
      </dl>

      {triage.error ? (
        <div role="alert" className="alert alert-error alert-soft mb-6 text-sm">
          <span>{triage.error}</span>
        </div>
      ) : null}

      <section className="mb-6" aria-labelledby="diagnosis-evidence-heading">
        <h2 id="diagnosis-evidence-heading" className="mb-2 text-sm font-medium">
          Cited tasks &amp; figures
        </h2>
        {evidence.length > 0 ? (
          <DiagnosisEvidence tasks={evidence} size="comfortable" />
        ) : (
          <p className="text-xs text-base-content/60">This diagnosis cites no task results.</p>
        )}
      </section>

      <section aria-labelledby="diagnosis-report-heading">
        <h2 id="diagnosis-report-heading" className="mb-2 text-sm font-medium">
          Full diagnosis report
        </h2>
        {triage.summary ? (
          <div className="rounded-lg border border-base-300 bg-base-100 p-4 text-sm">
            <MarkdownContent content={triage.summary} />
          </div>
        ) : (
          <p className="text-xs text-base-content/60">
            {executionTriageActive(triage)
              ? "The Agent is still diagnosing; the report appears here when it finishes."
              : "This diagnosis has no report."}
          </p>
        )}
      </section>

      <DiagnosisEvidenceBundle
        evaluationId={triage.evaluation_id}
        toolCallCount={triage.tool_call_count ?? null}
        version={`${executionTriageStatus(triage)}:${triage.completed_at ?? ""}:${triage.tool_call_count ?? ""}`}
      />

      <ExecutionDiagnosisRequestModal
        isOpen={requesting}
        onClose={() => setRequesting(false)}
        executionId={triage.execution_id}
        scopeLabel={scopeLabel}
        qid={triage.qid ?? undefined}
        taskId={triage.task_id ?? undefined}
        // The new diagnosis has its own report, which polls while it runs.
        onStarted={(created) => navigate({ href: executionDiagnosisHref(created.evaluation_id) })}
      />
    </PageContainer>
  );
}
