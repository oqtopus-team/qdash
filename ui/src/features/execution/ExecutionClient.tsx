import { useEffect, useId, useMemo, useRef, useState } from "react";

import { useQueryClient } from "@tanstack/react-query";
import { Download, GitBranch, Info, LayoutGrid, SlidersHorizontal, StopCircle } from "lucide-react";

import {
  type ExecutionCrumb,
  type SessionReturnContext,
  calibrationSessionDetailHref,
  executionDetailHref,
  executionListHref,
  runAnchorId,
} from "@/lib/executionArea";
import {
  type ExecutionTab,
  useExecutionDetailExplorerState,
  useExecutionListReturn,
} from "@/hooks/url-state/useExecutionDetailUrlState";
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
import { ExecutionFilterResultsPanel } from "./ExecutionFilterResultsPanel";
import { ExecutionRuntimeSummary } from "./ExecutionRuntimeSummary";
import { ExecutionTargetPlanPanel } from "./ExecutionTargetPlanPanel";
import { readFilterResults } from "./executionFilterResults";
import { readTargetPlans } from "./executionTargetPlan";
import { ExecutionTaskTopology } from "./ExecutionTaskTopology";
import { PlannedStatusBadge } from "./PlannedStatusBadge";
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
import { ViewSwitch, type ViewSwitchItem, viewSwitchTabId } from "@/components/ui/ViewSwitch";
import { useProject } from "@/contexts/ProjectContext";
import { useGetChip } from "@/client/chip/chip";
import { useBrowseExecution, useBrowseExecutionGraph } from "@/hooks/useBrowseQueries";
import { useExecutionCancellation } from "@/hooks/useExecutionCancellation";
import { chipTopologyId, useTopologyConfig } from "@/hooks/useTopologyConfig";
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

const EXECUTION_TABS: readonly ViewSwitchItem<ExecutionTab>[] = [
  {
    value: "flow",
    label: "Flow",
    icon: <GitBranch aria-hidden="true" />,
  },
  {
    value: "topology",
    label: "Topology",
    icon: <LayoutGrid aria-hidden="true" />,
  },
  {
    value: "parameters",
    label: "Parameters",
    icon: <SlidersHorizontal aria-hidden="true" />,
  },
  {
    value: "details",
    label: "Details",
    icon: <Info aria-hidden="true" />,
  },
];

export function ExecutionDetailClient({ chipId, executionId }: ExecutionDetailClientProps) {
  const [showCancelConfirm, setShowCancelConfirm] = useState(false);
  const panelId = useId();

  // The project the execution was read from; links to its calibration session stay in it.
  const { projectId } = useProject();
  // The Executions list view this page was opened from; an absent or invalid value is the default.
  const listView = useExecutionListReturn();
  // The open tab, and the call, target and matrix filter the Flow and Topology tabs share.
  const {
    tab: activeTab,
    call,
    target,
    query,
    failedOnly,
    setTab,
    setCall,
    setTarget,
    setQuery,
    setFailedOnly,
  } = useExecutionDetailExplorerState();
  const { data: chipData } = useGetChip(chipId, {
    query: { staleTime: Infinity, gcTime: Infinity, enabled: !!chipId },
  });
  const topology = useTopologyConfig(chipTopologyId(chipData?.data));
  const muxGroups = topology?.muxGroups;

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
  const filterResults = useMemo(() => readFilterResults(execution?.note), [execution?.note]);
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

  // A schedule step: no tasks, figures or published parameters to show.
  const transformStep = isTransformExecution(execution.note);
  // Filters with no calibration step beside them ran no task either.
  const onlyFiltered = execution.note?.step_kind === "filter" && filterResults.length > 0;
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

  const hasExecutionNote =
    execution.note && typeof execution.note === "object" && Object.keys(execution.note).length > 0;
  const showMultiSegmentStrip = Boolean(planned && runId && planned.overview.segments.length > 1);

  return (
    <div className="w-full px-4 py-4">
      <div className="space-y-3">
        <div className="space-y-2 border-b border-base-300/70 pb-3">
          <ExecutionBreadcrumbs crumbs={crumbs} />

          <div
            className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between"
            data-coachmark="execution-header"
          >
            <div className="flex min-w-0 flex-wrap items-center gap-2.5">
              <h1 className="text-xl font-medium tracking-tight break-all">{execution.name}</h1>
              {execution.status ? <PlannedStatusBadge status={execution.status} /> : null}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <CopyLinkButton />
              {isCancellable && (
                <button
                  type="button"
                  onClick={() => setShowCancelConfirm(true)}
                  disabled={cancelMutation.isPending}
                  className="btn btn-error btn-sm"
                >
                  <StopCircle data-icon="inline-start" aria-hidden="true" />
                  {cancelMutation.isPending ? "Cancelling..." : "Cancel Execution"}
                </button>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-base-content/60">
            <Tooltip>
              <TooltipTrigger asChild>
                <span
                  className="inline-flex items-center font-mono text-base-content/80 tabular-nums"
                  tabIndex={0}
                >
                  <span className="sr-only">Duration:</span>
                  <span>{liveDuration.display ?? "-"}</span>
                </span>
              </TooltipTrigger>
              <TooltipContent side="bottom">
                {liveDuration.elapsedMs !== null && !execution.end_at
                  ? formatDetailedDuration(liveDuration.elapsedMs)
                  : calculateDetailedDuration(execution.start_at, execution.end_at)}
              </TooltipContent>
            </Tooltip>
            <span aria-hidden="true" className="text-base-content/25">
              ·
            </span>
            <span className="tabular-nums">
              <span className="sr-only">Start:</span>
              <time>{formatDateTimeUtil(execution.start_at)}</time>
              {execution.end_at && (
                <>
                  <span aria-hidden="true" className="mx-1 text-base-content/35">
                    →
                  </span>
                  <span className="sr-only">End:</span>
                  <time>{formatDateTimeUtil(execution.end_at)}</time>
                </>
              )}
            </span>
            <span aria-hidden="true" className="text-base-content/25">
              ·
            </span>
            <span className="flex min-w-0 items-center gap-1.5">
              {isAgentDispatched(execution.agent_session) ? (
                <>
                  <span className="sr-only">Run by:</span>
                  <ExecutionActor actor={execution} link={execution.agent_session} />
                </>
              ) : (
                <>
                  <span className="sr-only">User:</span>
                  <span className="truncate">{recordedUserLabel(execution)}</span>
                  {execution.reported_origin ? (
                    <ReportedOriginBadge origin={execution.reported_origin} />
                  ) : null}
                </>
              )}
            </span>
          </div>

          <ExecutionAgentSessionNotice
            link={execution.agent_session}
            chipId={execution.chip_id || chipId}
          />
          {showMultiSegmentStrip && planned && runId && (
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

        {transformStep || onlyFiltered ? (
          <div className="space-y-4">
            {transformStep ? (
              <div className="card border border-base-300/60 bg-base-100 p-5">
                <h2 className="mb-4 text-sm font-medium">Step outcome</h2>
                <TransformStepOutcome note={execution.note} status={execution.status} />
              </div>
            ) : (
              <ExecutionFilterResultsPanel results={filterResults} />
            )}
            <ExecutionCalibrationNotice
              link={execution.calibration_session}
              origin={execution.reported_origin}
              projectId={projectId}
              sessionReturn={sessionReturn}
            />
          </div>
        ) : (
          <div className="space-y-4">
            <ViewSwitch
              items={EXECUTION_TABS}
              value={activeTab}
              onValueChange={setTab}
              ariaLabel="Execution view"
              size="sm"
              panelId={panelId}
            />

            <div id={panelId} role="tabpanel" aria-labelledby={viewSwitchTabId(panelId, activeTab)}>
              {activeTab === "flow" && (
                <div className="overflow-hidden rounded-box border border-base-300/60 bg-base-100">
                  <h2 className="sr-only">Execution Flow</h2>
                  {graph ? (
                    <ExecutionDAG
                      graph={graph}
                      pollInterval={pollInterval}
                      planned={planned}
                      selectedNodeId={call}
                      onSelectCall={setCall}
                      selectedTarget={target}
                      onSelectTarget={setTarget}
                      matrixQuery={query}
                      onMatrixQueryChange={setQuery}
                      failedOnly={failedOnly}
                      onFailedOnlyChange={setFailedOnly}
                      muxGroups={muxGroups}
                    />
                  ) : (
                    <ExecutionTasksPlaceholder isLoading={isGraphLoading} isError={isGraphError} />
                  )}
                </div>
              )}

              {activeTab === "topology" &&
                (graph ? (
                  <ExecutionTaskTopology
                    chipId={chipId}
                    executionName={execution.name}
                    executionStatus={execution.status}
                    graph={graph}
                    targetPlans={targetPlans}
                    pollInterval={pollInterval}
                    selectedNodeId={call}
                    onSelectNode={setCall}
                    selectedTarget={target}
                    onSelectTarget={setTarget}
                  />
                ) : (
                  <div className="card border border-base-300/60 bg-base-100 p-5">
                    <ExecutionTasksPlaceholder isLoading={isGraphLoading} isError={isGraphError} />
                  </div>
                ))}

              {activeTab === "parameters" && (
                <div
                  id="parameter-changes"
                  className="card border border-base-300/60 bg-base-100 p-5"
                >
                  <div className="mb-3">
                    <h2 className="text-sm font-medium">Parameter changes</h2>
                    <p className="text-xs text-base-content/60">
                      Values this run wrote to the calibration database, against the previous run.
                    </p>
                  </div>
                  <ExecutionParameterChanges chipId={chipId} executionId={executionId} />
                </div>
              )}

              {activeTab === "details" && (
                <div className="space-y-4">
                  <ExecutionAiDiagnosisPanel
                    executionId={executionId}
                    executionStatus={execution.status}
                  />
                  <ExecutionRuntimeSummary status={execution.status} note={execution.note} />
                  <ExecutionFilterResultsPanel results={filterResults} />
                  <ExecutionTargetPlanPanel plans={targetPlans} />
                  <ExecutionCalibrationNotice
                    link={execution.calibration_session}
                    origin={execution.reported_origin}
                    projectId={projectId}
                    sessionReturn={sessionReturn}
                  />
                  {hasExecutionNote && (
                    <div className="card border border-base-300/60 bg-base-100 p-5">
                      <details className="collapse collapse-arrow border border-base-300">
                        <summary className="collapse-title text-sm font-medium">
                          Execution Note
                        </summary>
                        <div className="collapse-content">
                          <div className="space-y-4 pt-4">
                            <div className="flex justify-end">
                              <button
                                type="button"
                                onClick={() => {
                                  const jsonStr = JSON.stringify(execution.note, null, 2);
                                  const blob = new Blob([jsonStr], {
                                    type: "application/json",
                                  });
                                  saveBlob(blob, `execution_note_${chipId}_${executionId}.json`);
                                }}
                                className="btn btn-primary btn-sm"
                              >
                                <Download data-icon="inline-start" aria-hidden="true" />
                                Download JSON
                              </button>
                            </div>
                            <pre className="max-h-96 overflow-x-auto rounded-lg bg-base-200 p-4 text-xs">
                              <code>{JSON.stringify(execution.note, null, 2)}</code>
                            </pre>
                          </div>
                        </div>
                      </details>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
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
