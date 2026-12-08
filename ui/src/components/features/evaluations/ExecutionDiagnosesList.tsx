"use client";

import { RefreshCw } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";
import { useEffect } from "react";

import { useListExecutionTriages } from "@/client/evaluation/evaluation";
import {
  DiagnosisChatLink,
  DiagnosisModelMeta,
  DiagnosisReportLink,
  ExecutionTriageStatusBadge,
} from "@/components/features/execution/ExecutionAiDiagnosis";
import {
  EXECUTION_TRIAGE_POLL_MS,
  executionTriageActive,
  executionTriageScopeLabel,
  executionTriageSummaryPreview,
} from "@/components/features/execution/executionTriageDisplay";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { QubitTile } from "@/components/ui/QubitTile";
import { RefreshErrorAlert } from "@/components/ui/RefreshErrorAlert";
import { useProject } from "@/contexts/ProjectContext";
import { executionDetailHref } from "@/lib/executionArea";
import { formatDateTime } from "@/lib/utils/datetime";
import type { ExecutionTriageResponse } from "@/schemas";

import { lastRunsPage, runsPage, runsPageParams } from "./evaluationRunsPaging";

function DiagnosisCard({
  triage,
  projectId,
}: {
  triage: ExecutionTriageResponse;
  projectId: string | null;
}) {
  const preview = executionTriageSummaryPreview(triage.summary);
  const flagged = triage.flagged_qids ?? [];
  return (
    <li className="rounded-lg border border-base-300 bg-base-100 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <ExecutionTriageStatusBadge triage={triage} />
        <span className="badge badge-outline badge-sm">{executionTriageScopeLabel(triage)}</span>
        <span className="badge badge-ghost badge-sm">Read-only</span>
        <DiagnosisModelMeta triage={triage} />
        <span className="ml-auto flex flex-wrap items-center gap-2">
          <DiagnosisReportLink triage={triage} />
          <DiagnosisChatLink triage={triage} />
        </span>
      </div>
      <AppLink
        href={executionDetailHref(triage.chip_id, triage.execution_id, projectId)}
        className="link link-hover mt-2 block truncate text-sm font-medium"
      >
        {triage.execution_name || triage.execution_id}
      </AppLink>
      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-base-content/60">
        <span>{triage.chip_id}</span>
        <span className="font-mono">{triage.execution_id}</span>
        <span>by {triage.triggered_by}</span>
        <span>Requested {formatDateTime(triage.requested_at)}</span>
      </div>
      {flagged.length > 0 && (
        <div className="mt-2 flex flex-wrap items-center gap-1 text-xs text-base-content/60">
          <span>{triage.flagged_count ?? flagged.length} flagged on</span>
          {flagged.map((qid) => (
            <QubitTile key={qid} qid={qid} />
          ))}
        </div>
      )}
      {triage.error ? (
        <p className="mt-2 line-clamp-2 text-xs text-error">{triage.error}</p>
      ) : preview ? (
        <p className="mt-2 line-clamp-2 text-xs text-base-content/70">{preview}</p>
      ) : null}
    </li>
  );
}

/** Read-only AI diagnoses of executions in the project, newest first, one page at a time. */
export function ExecutionDiagnosesList({
  chipId,
  page,
  setPage,
  onClearChip,
}: {
  chipId: string;
  page: number;
  setPage: (page: number, options?: { replace?: boolean }) => void;
  onClearChip: () => void;
}) {
  const { projectId } = useProject();
  const {
    data: response,
    isLoading,
    isError,
    isFetching,
    refetch,
  } = useListExecutionTriages(
    { chip_id: chipId || undefined, ...runsPageParams(page) },
    {
      query: {
        refetchInterval: (query) =>
          query.state.data?.data.evaluations.some(executionTriageActive)
            ? EXECUTION_TRIAGE_POLL_MS
            : false,
      },
    },
  );
  const data = response?.data;
  const paging = data
    ? runsPage(
        { runs: data.evaluations, skip: data.skip, has_more: data.has_more, total: data.total },
        page,
      )
    : null;
  const retry = () => void refetch();

  const correctedPage = paging?.correctedPage ?? null;
  useEffect(() => {
    if (correctedPage !== null && correctedPage !== page) setPage(correctedPage, { replace: true });
  }, [correctedPage, page, setPage]);

  if (isLoading || (correctedPage !== null && correctedPage !== page)) {
    return (
      <div className="flex justify-center py-16">
        <span className="loading loading-spinner loading-lg" />
      </div>
    );
  }
  if (!paging) {
    return isError ? (
      <ErrorCard
        title="Could not load execution diagnoses"
        message="The request failed. Check the connection and try again."
        onRetry={retry}
        retrying={isFetching}
      />
    ) : null;
  }
  const refreshError = isError ? (
    <RefreshErrorAlert
      className="mb-3"
      message="Could not refresh execution diagnoses. This list may be out of date."
      onRetry={retry}
      retrying={isFetching}
    />
  ) : null;
  if (paging.items.length === 0) {
    return (
      <>
        {refreshError}
        {chipId ? (
          <EmptyState
            title="No execution diagnoses on this chip"
            description="Clear the chip filter to see every diagnosis."
            emoji="magnifying-glass"
            action={
              <button type="button" className="btn btn-sm" onClick={onClearChip}>
                Clear chip filter
              </button>
            }
          />
        ) : (
          <EmptyState
            title="No execution diagnoses"
            description="Start one from an execution page (AI Diagnosis) or from a failed task."
            emoji="robot"
          />
        )}
      </>
    );
  }
  return (
    <>
      {refreshError}
      <div className="mb-2 flex items-center gap-3 text-xs text-base-content/60" aria-live="polite">
        <span className="font-mono">
          Diagnoses {paging.first}-{paging.last} of {paging.total}
        </span>
        {isFetching && (
          <span className="inline-flex items-center gap-1">
            <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            Refreshing
          </span>
        )}
      </div>
      <ul className="space-y-3" aria-label="Execution diagnoses">
        {paging.items.map((triage) => (
          <DiagnosisCard key={triage.evaluation_id} triage={triage} projectId={projectId} />
        ))}
      </ul>
      {(paging.hasPrevious || paging.hasNext) && (
        <nav
          className="mt-6 flex items-center justify-center gap-3"
          aria-label="Execution diagnoses pages"
        >
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            disabled={!paging.hasPrevious}
            onClick={() => setPage(paging.page - 1)}
          >
            Previous
          </button>
          <span className="text-sm text-base-content/60">
            Page {paging.page} of {Math.max(paging.page, lastRunsPage(paging.total))}
          </span>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            disabled={!paging.hasNext}
            onClick={() => setPage(paging.page + 1)}
          >
            Next
          </button>
        </nav>
      )}
    </>
  );
}
