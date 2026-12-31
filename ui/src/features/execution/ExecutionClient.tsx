import { useEffect, useMemo, useRef, useState } from "react";

import { useQueryClient } from "@tanstack/react-query";
import { Calendar, ChevronRight, Clock, Download, StopCircle, UserRound } from "lucide-react";

import {
  type ExecutionCrumb,
  type SessionReturnContext,
  calibrationSessionDetailHref,
  executionDetailHref,
  executionListHref,
  runAnchorId,
} from "@/lib/executionArea";
import { useExecutionListReturn } from "@/hooks/url-state/useExecutionDetailUrlState";
import { executionDetailPollInterval } from "@/lib/executionPolling";
import { isExecutionCancellable, isExecutionTerminal } from "@/lib/executionStatus";
import { isTransformExecution } from "@/lib/transformStep";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime as formatDateTimeUtil, normalizeUtcInput } from "@/lib/utils/datetime";

import { ExecutionAgentSessionNotice } from "./ExecutionAgentSessionNotice";
import { ExecutionAiDiagnosisPanel } from "./ExecutionAiDiagnosis";
import { ExecutionBreadcrumbs } from "./ExecutionAreaNav";
import { ExecutionCalibrationNotice, ReportedOriginBadge } from "./ExecutionCalibrationContext";
import { ExecutionDAG } from "./ExecutionDAG";
import { ExecutionParameterChanges } from "./ExecutionParameterChanges";
import { ExecutionRunContext } from "./ExecutionRunContext";
import { ExecutionRunSummary } from "./ExecutionRunSummary";
import { ExecutionRuntimeSummary } from "./ExecutionRuntimeSummary";
import { ExecutionTargetPlanPanel } from "./ExecutionTargetPlanPanel";
import { readTargetPlans } from "./executionTargetPlan";
import { ExecutionTaskTopology } from "./ExecutionTaskTopology";
import { EXECUTION_GRAPH_PARAMS, EXECUTION_METADATA_PARAMS } from "./executionDetailPrefetch";
import { graphRunActivity } from "./executionRunActivity";
import { TransformStepOutcome } from "./TransformStepOutcome";
import { useCalibrationRun } from "./useCalibrationRun";
import { useLiveElapsedTime } from "./useLiveElapsedTime";

import { InvestigateWithAiButton } from "@/features/chat/InvestigateWithAiButton";
import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { CancelExecutionModal } from "@/features/execution/CancelExecutionModal";
import {
  ExecutionActor,
  isAgentDispatched,
  recordedUserLabel,
} from "@/features/execution/ExecutionAttribution";
import { ExecutionDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { useToast } from "@/components/ui/Toast";
import { useProject } from "@/contexts/ProjectContext";
import { useBrowseExecution, useBrowseExecutionGraph } from "@/hooks/useBrowseQueries";
import { useExecutionCancellation } from "@/hooks/useExecutionCancellation";
import {
  invalidateBrowseResource,
  invalidateExecutions,
  invalidateTaskResults,
} from "@/lib/browse/invalidation";
import { saveBlob } from "@/lib/utils/download";

interface ExecutionDetailClientProps {
  chipId: string;
  executionId: string;
}

function formatDetailedDuration(diffMs: number): string {
  const days = Math.floor(diffMs / (1000 * 60 * 60 * 24));
  const hours = Math.floor((diffMs % (1000 * 60 * 60 * 24)) / (1000 * 60 * 60));
  const minutes = Math.floor((diffMs % (1000 * 60 * 60)) / (1000 * 60));
  const seconds = Math.floor((diffMs % (1000 * 60)) / 1000);

  const parts = [];
  if (days > 0) parts.push(`${days} days`);
  if (hours > 0) parts.push(`${hours} hours`);
  if (minutes > 0) parts.push(`${minutes} minutes`);
  if (seconds > 0) parts.push(`${seconds} seconds`);

  return parts.length > 0 ? parts.join(", ") : "0 seconds";
}

function calculateDetailedDuration(
  start: string | null | undefined,
  end: string | null | undefined,
): string {
  if (!start || !end) return "-";
  const diffMs = Date.parse(normalizeUtcInput(end)) - Date.parse(normalizeUtcInput(start));
  return Number.isFinite(diffMs) ? formatDetailedDuration(diffMs) : "-";
}

/**
 * Reloads what is shown of the execution once it ends. Its tasks are polled apart from its status,
 * so the poll that reports the end stops the others before they have read the last results.
 */
function useReloadOnceEnded(
  executionId: string,
  projectId: string | null,
  status: string | undefined,
) {
  const queryClient = useQueryClient();
  const runningExecutionId = useRef<string | null>(null);
  useEffect(() => {
    if (!status) return;
    if (!isExecutionTerminal(status)) {
      runningExecutionId.current = executionId;
    } else if (runningExecutionId.current === executionId) {
      runningExecutionId.current = null;
      void invalidateExecutions(queryClient, projectId, executionId);
      void invalidateTaskResults(queryClient, projectId);
      // The run's workflow shows this execution's status and may have moved on to the next one.
      if (projectId) void invalidateBrowseResource(queryClient, projectId, "/calibration-sessions");
    }
  }, [queryClient, executionId, projectId, status]);
}

/** Stands in for the task graph while it loads or when it could not be read. */
function ExecutionTasksPlaceholder({
  isLoading,
  isError,
}: {
  isLoading: boolean;
  isError: boolean;
}) {
  if (isLoading) {
    return (
      <p
        role="status"
        className="flex h-[600px] items-center justify-center gap-2 text-sm text-base-content/60"
      >
        <span className="loading loading-spinner loading-sm" aria-hidden="true" />
        Loading task graph
      </p>
    );
  }
  return isError ? (
    <p role="alert" className="rounded-box bg-error/10 px-3 py-2 text-sm">
      The task graph could not be loaded
    </p>
  ) : null;
}

export function ExecutionDetailClient({ chipId, executionId }: ExecutionDetailClientProps) {
  const [showCancelConfirm, setShowCancelConfirm] = useState(false);
  // Folded by default; the comparison is fetched only once the user opens it.
  const [parameterChangesOpen, setParameterChangesOpen] = useState(false);

  // The project the execution was read from; links to its calibration session stay in it.
  const { projectId } = useProject();
  // The Executions list view this page was opened from; an absent or invalid value is the default.
  const listView = useExecutionListReturn();
  const {
    data: executionDetailData,
    isLoading: isDetailLoading,
    isError: isDetailError,
  } = useBrowseExecution(executionId, EXECUTION_METADATA_PARAMS, {
    refetchInterval: (query) => executionDetailPollInterval(query.state.data?.data.status),
  });
  const execution = executionDetailData?.data;
  const executionStatus = execution?.status;
  // Everything read about the tasks polls as long as the execution runs.
  const pollInterval = execution ? executionDetailPollInterval(executionStatus) : false;
  const {
    data: graphData,
    isLoading: isGraphLoading,
    isError: isGraphError,
  } = useBrowseExecutionGraph(executionId, EXECUTION_GRAPH_PARAMS, {
    refetchInterval: pollInterval,
  });
  const graph = graphData?.data;
  const runActivity = useMemo(() => graphRunActivity(graph?.nodes ?? []), [graph?.nodes]);
  useReloadOnceEnded(executionId, projectId, executionStatus);

  const calibration = execution?.calibration_session;
  // An agent session's execution is linked to a calibration session too, but to no run of it.
  const runId =
    calibration?.via === "calibration_run" ? (calibration.calibration_run_id ?? null) : null;
  const { run } = useCalibrationRun(
    calibration && runId ? { sessionId: calibration.calibration_session_id, runId } : null,
    projectId,
  );
  const overview = run?.workflow_overview;
  const executionChip = execution?.chip_id || chipId;
  const { date, flat, page } = listView;
  const planned = useMemo(
    () =>
      overview
        ? {
            overview,
            executionHref: (id: string) =>
              executionDetailHref(executionChip, id, projectId, { date, flat, page }),
          }
        : null,
    [overview, executionChip, projectId, date, flat, page],
  );

  const cancelMutation = useExecutionCancellation(executionId);
  const toast = useToast();

  const liveDuration = useLiveElapsedTime({
    status: execution?.status,
    startAt: execution?.start_at,
    elapsedTime: execution?.elapsed_time,
  });

  const targetPlans = useMemo(() => readTargetPlans(execution?.note), [execution?.note]);
  const flowRunId = execution?.note?.flow_run_id as string | undefined;

  const isCancellable = !!flowRunId && isExecutionCancellable(execution?.status);

  const handleCancel = () => {
    if (!flowRunId) return;
    cancelMutation.mutate(
      { flowRunId },
      {
        onSuccess: () => {
          toast.success("Cancellation requested successfully");
          setShowCancelConfirm(false);
        },
        onError: (error) => {
          toast.error(getApiErrorMessage(error, "Failed to cancel execution"));
          setShowCancelConfirm(false);
        },
      },
    );
  };

  if (isDetailLoading) {
    return <ExecutionDetailPageSkeleton />;
  }
  if (isDetailError) return <div>Error loading execution details.</div>;
  if (!executionDetailData || !execution) return <div>No data found.</div>;

  // A filter or schedule step: no tasks, figures or published parameters to show.
  const transformStep = isTransformExecution(execution.note);
  // The Executions list on this chip, with the day, grouping and page this page was opened
  // from; the session page it links to returns there too.
  const listContext = { chip: executionChip, ...listView };
  const sessionReturn: SessionReturnContext = { from: "executions", list: listContext };
  const crumbs: ExecutionCrumb[] = [
    {
      label: "Execution",
      href: executionListHref({ chipId: executionChip, projectId, ...listView }),
    },
  ];
  // Only the session and run the server recorded for this execution; nothing is inferred.
  if (calibration) {
    const sessionHref = calibrationSessionDetailHref(
      calibration.calibration_session_id,
      projectId,
      sessionReturn,
    );
    const objective = calibration.objective || calibration.calibration_session_id;
    crumbs.push({ label: objective, title: objective, href: sessionHref });
    if (runId) {
      crumbs.push({
        label: `Run ${runId.slice(0, 8)}`,
        title: `Run ${runId}`,
        href: `${sessionHref}#${runAnchorId(runId)}`,
      });
    }
  }

  return (
    <div className="w-full px-4 py-6">
      <div className="space-y-6">
        <ExecutionBreadcrumbs crumbs={crumbs} />

        <div className="space-y-4">
          <div
            className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4"
            data-coachmark="execution-header"
          >
            <h1 className="text-xl font-medium break-all">{execution.name}</h1>
            <div className="flex flex-col sm:flex-row gap-2 sm:gap-4">
              <CopyLinkButton />
              {isCancellable && (
                <button
                  onClick={() => setShowCancelConfirm(true)}
                  disabled={cancelMutation.isPending}
                  className="bg-error text-error-content px-4 py-2 rounded flex items-center justify-center hover:opacity-80 transition-colors text-sm disabled:opacity-50"
                >
                  <StopCircle className="mr-2" size={16} />
                  {cancelMutation.isPending ? "Cancelling..." : "Cancel Execution"}
                </button>
              )}
            </div>
          </div>

          <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-6 text-sm bg-base-100/50 px-4 py-3 rounded-lg">
            <div className="flex items-center text-base-content/70">
              <Calendar className="mr-2 text-info/70 flex-shrink-0" size={14} />
              <span className="font-medium mr-1">Start:</span>
              <time className="truncate">{formatDateTimeUtil(execution.start_at)}</time>
            </div>
            <div className="flex items-center text-base-content/70">
              <Calendar className="mr-2 text-info/70 flex-shrink-0" size={14} />
              <span className="font-medium mr-1">End:</span>
              <time className="truncate">{formatDateTimeUtil(execution.end_at)}</time>
            </div>
            <Tooltip>
              <TooltipTrigger asChild>
                <div className="flex items-center text-base-content/70" tabIndex={0}>
                  <Clock className="mr-2 text-info/70 flex-shrink-0" size={14} />
                  <span className="font-medium mr-1">Duration:</span>
                  <span className="tabular-nums">{liveDuration.display ?? "-"}</span>
                </div>
              </TooltipTrigger>
              <TooltipContent side="bottom">
                {liveDuration.elapsedMs !== null && !execution.end_at
                  ? formatDetailedDuration(liveDuration.elapsedMs)
                  : calculateDetailedDuration(execution.start_at, execution.end_at)}
              </TooltipContent>
            </Tooltip>
            <div className="flex items-center text-base-content/70 min-w-0">
              {isAgentDispatched(execution.agent_session) ? (
                <>
                  <span className="font-medium mr-1">Run by:</span>
                  <ExecutionActor actor={execution} link={execution.agent_session} />
                </>
              ) : (
                <>
                  <UserRound className="mr-2 text-info/70 flex-shrink-0" size={14} />
                  <span className="font-medium mr-1">User:</span>
                  <span className="truncate">{recordedUserLabel(execution)}</span>
                  {execution.reported_origin ? (
                    <span className="ml-2">
                      <ReportedOriginBadge origin={execution.reported_origin} />
                    </span>
                  ) : null}
                </>
              )}
            </div>
          </div>
          <ExecutionAgentSessionNotice
            link={execution.agent_session}
            chipId={execution.chip_id || chipId}
          />
          <ExecutionCalibrationNotice
            link={execution.calibration_session}
            origin={execution.reported_origin}
            projectId={projectId}
            sessionReturn={sessionReturn}
          />
          {planned && runId && (
            <ExecutionRunContext
              overview={planned.overview}
              executionHref={planned.executionHref}
              runLabel={`Run ${runId.slice(0, 8)}`}
              executionId={graph?.execution_id ?? executionId}
            />
          )}
          <ExecutionRunSummary
            status={execution.status}
            activity={runActivity}
            startAt={execution.start_at}
            elapsedTime={execution.elapsed_time}
          />
          {!transformStep && (
            <ExecutionRuntimeSummary status={execution.status} note={execution.note} />
          )}
          {!transformStep && (
            <ExecutionAiDiagnosisPanel
              executionId={executionId}
              executionStatus={execution.status}
            />
          )}
          {execution.status === "failed" && (
            <TaskMessagePanel
              status="failed"
              message={execution.message}
              showEmptyFallback
              action={
                <InvestigateWithAiButton
                  target={{ executionId, chipId: execution.chip_id || chipId }}
                  surface="mini"
                />
              }
            />
          )}
        </div>

        {transformStep ? (
          <div className="card bg-base-100 p-6">
            <h2 className="text-sm font-medium mb-4">Step outcome</h2>
            <TransformStepOutcome note={execution.note} status={execution.status} />
          </div>
        ) : (
          <div className="card bg-base-100 p-6">
            <h2 className="text-sm font-medium mb-4">Execution Flow</h2>
            {graph ? (
              <ExecutionDAG graph={graph} pollInterval={pollInterval} planned={planned} />
            ) : (
              <ExecutionTasksPlaceholder isLoading={isGraphLoading} isError={isGraphError} />
            )}
          </div>
        )}

        {!transformStep && <ExecutionTargetPlanPanel plans={targetPlans} />}

        {!transformStep && (
          <div id="parameter-changes" className="card bg-base-100 p-6">
            <details className="group" open={parameterChangesOpen}>
              <summary
                className="flex cursor-pointer list-none items-start gap-1.5"
                onClick={(event) => {
                  // Controlled so the comparison (and its requests) exists only while open.
                  event.preventDefault();
                  setParameterChangesOpen((current) => !current);
                }}
              >
                <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-base-content/60 transition-transform group-open:rotate-90" />
                <div>
                  <h2 className="text-sm font-medium mb-1">Parameter changes</h2>
                  <p className="text-xs text-base-content/60">
                    Values this run wrote to the calibration database, against the previous run.
                  </p>
                </div>
              </summary>
              {parameterChangesOpen && (
                <div className="mt-3">
                  <ExecutionParameterChanges chipId={chipId} executionId={executionId} />
                </div>
              )}
            </details>
          </div>
        )}

        {/* Execution Note (if available) */}
        {execution.note &&
          typeof execution.note === "object" &&
          Object.keys(execution.note).length > 0 && (
            <div className="card bg-base-100 p-6">
              <details className="collapse collapse-arrow border border-base-300">
                <summary className="collapse-title text-sm font-medium">Execution Note</summary>
                <div className="collapse-content">
                  <div className="pt-4 space-y-4">
                    <div className="flex justify-end">
                      <button
                        onClick={() => {
                          const jsonStr = JSON.stringify(execution.note, null, 2);
                          const blob = new Blob([jsonStr], {
                            type: "application/json",
                          });
                          saveBlob(blob, `execution_note_${chipId}_${executionId}.json`);
                        }}
                        className="btn btn-sm btn-primary"
                      >
                        <Download data-icon="inline-start" />
                        Download JSON
                      </button>
                    </div>
                    <pre className="bg-base-200 p-4 rounded-lg overflow-x-auto text-xs max-h-96">
                      <code>{JSON.stringify(execution.note, null, 2)}</code>
                    </pre>
                  </div>
                </div>
              </details>
            </div>
          )}

        {!transformStep && graph && (
          <ExecutionTaskTopology
            chipId={chipId}
            executionName={execution.name}
            executionStatus={execution.status}
            graph={graph}
            targetPlans={targetPlans}
            pollInterval={pollInterval}
          />
        )}
      </div>

      <CancelExecutionModal
        isOpen={showCancelConfirm}
        isPending={cancelMutation.isPending}
        onConfirm={handleCancel}
        onClose={() => setShowCancelConfirm(false)}
      />
    </div>
  );
}
