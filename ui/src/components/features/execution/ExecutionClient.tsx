"use client";

import { useEffect, useMemo, useState } from "react";

import { Calendar, ChevronRight, Clock, Download, StopCircle, UserRound } from "lucide-react";
import { useQueryStates } from "nuqs";

import {
  type ExecutionCrumb,
  type SessionReturnContext,
  calibrationSessionDetailHref,
  executionListHref,
  runAnchorId,
} from "@/lib/executionArea";
import { executionViewParsers } from "@/hooks/url-state";
import { isExecutionCancellable } from "@/lib/executionStatus";
import { isTransformExecution } from "@/lib/transformStep";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime as formatDateTimeUtil, normalizeUtcInput } from "@/lib/utils/datetime";

import { ExecutionAgentSessionNotice } from "./ExecutionAgentSessionNotice";
import { ExecutionAiDiagnosisPanel } from "./ExecutionAiDiagnosis";
import { ExecutionBreadcrumbs } from "./ExecutionAreaNav";
import { ExecutionCalibrationNotice, ReportedOriginBadge } from "./ExecutionCalibrationContext";
import { ExecutionDAG } from "./ExecutionDAG";
import { ExecutionParameterChanges } from "./ExecutionParameterChanges";
import { ExecutionRunSummary } from "./ExecutionRunSummary";
import { TransformStepOutcome } from "./TransformStepOutcome";
import { useLiveElapsedTime } from "./useLiveElapsedTime";

import type { ExecutionResponseDetail } from "@/schemas";

import { useGetExecution, useCancelExecution } from "@/client/execution/execution";
import { InvestigateWithAiButton } from "@/components/features/chat/InvestigateWithAiButton";
import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { CancelExecutionModal } from "@/components/features/execution/CancelExecutionModal";
import { ExecutionTopologyView } from "@/components/features/execution/ExecutionTopologyView";
import {
  ExecutionActor,
  isAgentDispatched,
  recordedUserLabel,
} from "@/components/features/execution/ExecutionAttribution";
import { ExecutionTaskDetailModal } from "@/components/features/execution/ExecutionTaskDetailModal";
import {
  distinctCallId,
  taskDetailTarget,
} from "@/components/features/execution/executionTopologyTasks";
import { gridFullscreenPanelClass } from "@/components/ui/GridFullscreenButton";
import { ExecutionDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { useToast } from "@/components/ui/Toast";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { useProject } from "@/contexts/ProjectContext";
import { useFullscreenPanel } from "@/hooks/useFullscreenPanel";
import { Combobox } from "@/components/ui/Combobox";
import { saveBlob } from "@/lib/utils/download";

type FilterOption = {
  value: string;
  label: string;
};

type TopologyMode = "1q" | "2q";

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

export function ExecutionDetailClient({ chipId, executionId }: ExecutionDetailClientProps) {
  const [topologyMode, setTopologyMode] = useState<TopologyMode>("1q");
  const [filterTaskName, setFilterTaskName] = useState<string>("");
  const [showCancelConfirm, setShowCancelConfirm] = useState(false);
  // Folded by default; the comparison is fetched only once the user opens it.
  const [parameterChangesOpen, setParameterChangesOpen] = useState(false);
  // A task result an AI diagnosis cites, opened from the diagnosis panel.
  const [citedTaskId, setCitedTaskId] = useState<string | null>(null);
  const { isFullscreen, toggleFullscreen } = useFullscreenPanel();

  // The project the execution was read from; links to its calibration session stay in it.
  const { projectId } = useProject();
  // The Executions list view this page was opened from; an absent or invalid value is the default.
  const [listView] = useQueryStates(executionViewParsers);
  const {
    data: executionDetailData,
    isLoading: isDetailLoading,
    isError: isDetailError,
  } = useGetExecution(executionId, {
    query: {
      // Refresh every 5 seconds
      refetchInterval: 5000,
      // Keep polling even when the window is in the background
      refetchIntervalInBackground: true,
    },
  });

  const cancelMutation = useCancelExecution();
  const toast = useToast();

  const execution = executionDetailData?.data as
    | (ExecutionResponseDetail & {
        tags?: string[];
        chip_id?: string;
        flow_name?: string;
      })
    | undefined;

  const liveDuration = useLiveElapsedTime({
    status: execution?.status,
    startAt: execution?.start_at,
    elapsedTime: execution?.elapsed_time,
  });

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

  const uniqueTaskNames = useMemo(() => {
    if (!execution?.task) return [];
    const names = new Set<string>();
    execution.task.forEach((task) => {
      const isCouplingTask = task.qid?.includes("-") ?? false;
      const matchesTopologyMode =
        topologyMode === "2q" ? isCouplingTask : task.qid ? !isCouplingTask : false;
      if (task.name && matchesTopologyMode) {
        names.add(task.name);
      }
    });
    return Array.from(names);
  }, [execution?.task, topologyMode]);

  const taskFilterOptions: FilterOption[] = useMemo(
    () => uniqueTaskNames.map((name) => ({ value: name, label: name })),
    [uniqueTaskNames],
  );

  useEffect(() => {
    const firstTaskName = uniqueTaskNames[0] ?? "";
    if (!filterTaskName || !uniqueTaskNames.includes(filterTaskName)) {
      setFilterTaskName(firstTaskName);
    }
  }, [filterTaskName, uniqueTaskNames]);

  // Filter tasks based on selected filters
  const filteredTasks = useMemo(() => {
    if (!execution?.task) return [];
    return execution.task.filter((task) => {
      const isCouplingTask = task.qid?.includes("-") ?? false;
      const matchesTopologyMode =
        topologyMode === "2q" ? isCouplingTask : task.qid ? !isCouplingTask : false;
      const matchesTaskName = !!filterTaskName && task.name === filterTaskName;
      return matchesTopologyMode && matchesTaskName;
    });
  }, [execution?.task, filterTaskName, topologyMode]);

  // Filter out tasks without task_id and ensure all required fields are present
  const validTasks = useMemo(() => {
    if (!execution?.task) return [];
    return execution.task
      .filter((task) => task.task_id)
      .map((task) => {
        const callId = distinctCallId(task);
        const taskName = `${task.name || "Unnamed Task"}${callId ? ` (${callId})` : ""}`;
        const displayName = task.qid ? `${task.qid}-${taskName}` : taskName;
        return {
          task_id: task.task_id as string,
          name: displayName,
          status: task.status || "unknown",
          upstream_id: task.upstream_id || undefined,
          start_at: task.start_at || undefined,
          end_at: task.end_at || undefined,
          elapsed_time: task.elapsed_time || undefined,
          figure_path: task.figure_path || undefined,
          input_parameters: task.input_parameters || undefined,
          output_parameters: task.output_parameters || undefined,
          warnings: task.warnings,
        };
      });
  }, [execution?.task]);

  if (isDetailLoading) {
    return <ExecutionDetailPageSkeleton />;
  }
  if (isDetailError) return <div>Error loading execution details.</div>;
  if (!executionDetailData || !execution) return <div>No data found.</div>;
  const citedTask = citedTaskId ? taskDetailTarget(execution.task ?? [], citedTaskId) : null;

  const executionChip = execution.chip_id || chipId;
  const calibration = execution.calibration_session;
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
    if (calibration.via === "pipeline_run" && calibration.pipeline_run_id) {
      const runId = calibration.pipeline_run_id;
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
          <ExecutionRunSummary
            status={execution.status}
            tasks={execution.task ?? []}
            startAt={execution.start_at}
            elapsedTime={execution.elapsed_time}
          />
          {!transformStep && (
            <ExecutionAiDiagnosisPanel
              executionId={executionId}
              executionStatus={execution.status}
              onSelectTask={setCitedTaskId}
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
            <ExecutionDAG tasks={validTasks} />
          </div>
        )}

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

        {!transformStep && (
          <div className={isFullscreen ? gridFullscreenPanelClass : "card bg-base-100 p-4 sm:p-6"}>
            <div
              className={`flex flex-col sm:flex-row sm:justify-between sm:items-center gap-2 ${
                isFullscreen ? "shrink-0" : "mb-4"
              }`}
            >
              <div>
                <h2 className="text-sm font-medium">Task Topology</h2>
                <p className="mt-1 text-xs text-base-content/60">
                  {filteredTasks.length} {topologyMode === "2q" ? "coupling" : "one-qubit"} tasks
                  shown on the chip layout
                </p>
              </div>
              <ViewSwitch
                ariaLabel="Topology target"
                size="sm"
                value={topologyMode}
                onValueChange={(mode) => {
                  setTopologyMode(mode);
                  setFilterTaskName("");
                }}
                items={[
                  { value: "1q", label: "Qubit" },
                  { value: "2q", label: "Coupling" },
                ]}
              />
            </div>

            {/* Filter Controls */}
            <div
              className={`flex flex-col sm:flex-row gap-2 sm:gap-4 ${isFullscreen ? "shrink-0" : "mb-4"}`}
            >
              <div className="form-control flex-1 min-w-0">
                <label className="label py-1" htmlFor="execution-task-filter">
                  <span className="label-text text-xs font-medium">Task Name</span>
                </label>
                <Combobox
                  id="execution-task-filter"
                  options={taskFilterOptions}
                  value={filterTaskName || null}
                  onValueChange={(taskName) => setFilterTaskName(taskName ?? "")}
                  placeholder="Select task"
                />
              </div>
            </div>

            <ExecutionTopologyView
              chipId={chipId}
              executionId={executionId}
              executionName={execution.name}
              executionStatus={execution.status}
              tasks={execution.task || []}
              topologyMode={topologyMode}
              filterTaskName={filterTaskName}
              isFullscreen={isFullscreen}
              onToggleFullscreen={toggleFullscreen}
            />
          </div>
        )}
      </div>

      {citedTask && (
        <ExecutionTaskDetailModal
          key={citedTaskId}
          isOpen
          tasks={citedTask.tasks}
          initialTaskIndex={citedTask.index}
          qid={citedTask.entityId}
          chipId={chipId}
          executionId={executionId}
          executionName={execution.name}
          executionStatus={execution.status}
          onClose={() => setCitedTaskId(null)}
        />
      )}

      <CancelExecutionModal
        isOpen={showCancelConfirm}
        isPending={cancelMutation.isPending}
        onConfirm={handleCancel}
        onClose={() => setShowCancelConfirm(false)}
      />
    </div>
  );
}
