"use client";

import { useMemo } from "react";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { ArrowLeft, RefreshCw, ExternalLink, CheckCircle, UserRound, Pencil } from "lucide-react";
import { useGetTaskResult } from "@/client/task/task";
import { useGetTaskFileSettings, useListTaskInfo } from "@/client/task-file/task-file";
import { TaskLineageSection } from "@/components/features/provenance/TaskLineageSection";
import { FigureStrip } from "@/components/charts/FigureStrip";
import { TaskFigure } from "@/components/charts/TaskFigure";
import { ExecutionTaskProgress } from "@/components/features/execution/ExecutionTaskProgress";
import { useRecordJourneyResultView } from "@/components/features/first-calibration/useRecordJourneyResultView";
import {
  TaskArtifactDownloads,
  hasTaskArtifactDownloads,
} from "@/components/features/chip/TaskArtifactDownloads";
import { TaskResultEvaluations } from "@/components/features/evaluations/TaskResultEvaluations";
import { TaskResultThreads } from "@/components/features/forum/TaskResultThreads";
import { SpectroscopyManualCorrection } from "@/components/features/task-results/SpectroscopyManualCorrection";
import { CalibrationGitHubSyncNotice } from "@/components/features/task-results/CalibrationGitHubSyncNotice";
import { TaskResultHistoryNavigation } from "@/components/features/task-results/TaskResultHistoryNavigation";
import type { CalibrationGitHubSync } from "@/schemas";
import { ParametersTable } from "@/components/features/metrics/ParametersTable";
import { TaskResultMemo } from "@/components/features/metrics/TaskResultMemo";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { TaskWarningsBadge, TaskWarningsPanel } from "@/components/ui/TaskWarnings";
import { InvestigateWithAiButton } from "@/components/features/chat/InvestigateWithAiButton";
import { failedTaskInvestigation } from "@/lib/agentInvestigation";
import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { EmptyState } from "@/components/ui/EmptyState";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/datetime";
import { QubitTile } from "@/components/ui/QubitTile";

const REANALYZABLE_TASKS = new Set(["CheckResonatorSpectroscopy", "CheckQubitSpectroscopy"]);

type ActorFields = {
  user_id?: string | null;
  username?: string;
};

function formatActorLabel(actor?: ActorFields | null) {
  if (actor?.username) return `@${actor.username}`;
  return actor?.user_id || "Unknown";
}

function StatusBadge({ status }: { status: string }) {
  const color =
    status === "success"
      ? "badge-success"
      : status === "failed"
        ? "badge-error"
        : status === "running"
          ? "badge-warning"
          : "badge-ghost";
  return <span className={`badge badge-sm ${color}`}>{status}</span>;
}

export function TaskResultDetailPage({ taskId }: { taskId: string }) {
  const router = useRouter();
  const navigate = useNavigate();
  // Task result
  const { data: taskResultResponse, isLoading: taskResultLoading } = useGetTaskResult(taskId, {
    query: {
      enabled: !!taskId,
      refetchInterval: (query) => {
        const status = query.state.data?.data.status;
        return status === "running" || status === "scheduled" || status === "pending"
          ? 2000
          : false;
      },
    },
  });
  const taskResult = taskResultResponse?.data;
  useRecordJourneyResultView(taskResult);
  const { data: taskFileSettings } = useGetTaskFileSettings();
  const defaultBackend = taskFileSettings?.data?.default_backend || "qubex";
  const { data: taskInfoData } = useListTaskInfo({ backend: defaultBackend });
  const inputParameterDefinitions = useMemo(
    () =>
      taskInfoData?.data?.tasks.find((task) => task.name === taskResult?.task_name)
        ?.input_parameters,
    [taskInfoData?.data?.tasks, taskResult?.task_name],
  );

  const canReExecute = !!taskResult;

  if (taskResultLoading) {
    return (
      <div className="flex justify-center py-16">
        <span className="loading loading-spinner loading-lg"></span>
      </div>
    );
  }

  // Not found
  if (!taskResult) {
    return (
      <EmptyState
        title="Task result not found"
        description="The requested task result does not exist or has been removed."
        emoji="magnifying-glass"
        action={
          <button onClick={() => router.history.back()} className="btn btn-sm btn-ghost">
            <ArrowLeft data-icon="inline-start" />
            Go back
          </button>
        }
      />
    );
  }

  const manualCorrections = (taskResult.re_executions ?? []).filter(
    (result) => result.task_name === "ManualParameterEdit",
  );
  const relatedExecutions = (taskResult.re_executions ?? []).filter(
    (result) => result.task_name !== "ManualParameterEdit",
  );

  return (
    <div className="max-w-4xl mx-auto">
      {/* Header */}
      <div className="flex items-center gap-3 mb-6">
        <button onClick={() => router.history.back()} className="btn btn-sm btn-ghost btn-square">
          <ArrowLeft className="h-4 w-4" />
        </button>
        <div className="flex items-center gap-3 flex-wrap flex-1 min-w-0">
          <span className="font-mono text-sm font-medium truncate">{taskId}</span>
          <QubitTile qid={taskResult.qid} />
          <StatusBadge status={taskResult.status} />
          <TaskWarningsBadge warnings={taskResult.warnings} />
          <div className="ml-auto flex items-center gap-2">
            <TaskResultHistoryNavigation
              taskId={taskId}
              taskName={taskResult.task_name}
              chipId={taskResult.chip_id}
              qid={taskResult.qid}
            />
            <CopyLinkButton />
            {canReExecute && (
              <button
                onClick={() =>
                  navigate({ href: `/tasks?sourceTaskId=${encodeURIComponent(taskId)}` })
                }
                className="btn btn-sm btn-primary"
              >
                <RefreshCw data-icon="inline-start" />
                Run again
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Task Info Box */}
      {taskResult.task_name === "ManualParameterEdit" && taskResult.status === "completed" && (
        <CalibrationGitHubSyncNotice
          key={taskId}
          result={{
            task_id: taskId,
            github_sync: taskResult.note?.github_sync as CalibrationGitHubSync | undefined,
          }}
        />
      )}
      {taskResult.task_name === "ManualParameterEdit" && (
        <div className="mb-4 overflow-hidden rounded-[var(--radius-box)] border border-success/30 bg-success/5">
          <div className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-start gap-3">
              <div className="rounded-full bg-success/15 p-2 text-success">
                <CheckCircle size={18} />
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-medium">Manual correction applied</h2>
                  <span className="badge badge-sm badge-success">Calibration DB updated</span>
                </div>
                <p className="mt-1 text-xs text-base-content/60">
                  {Object.keys(taskResult.output_parameters ?? {}).length} calibration
                  {Object.keys(taskResult.output_parameters ?? {}).length === 1
                    ? " value was"
                    : " values were"}{" "}
                  manually corrected. The source measurement remains unchanged.
                </p>
              </div>
            </div>
            {taskResult.source_task_id && (
              <a
                href={`/task-results/${taskResult.source_task_id}`}
                className="btn btn-sm btn-outline shrink-0"
              >
                View source result
                <ExternalLink data-icon="inline-end" />
              </a>
            )}
          </div>
        </div>
      )}

      <div className="bg-base-200/50 rounded-lg p-4 mb-4">
        <h2 className="text-sm font-medium mb-2">{taskResult.task_name}</h2>
        <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
          <div>
            <span className="text-base-content/50">Execution ID</span>
            <p className="font-mono truncate" title={taskResult.execution_id}>
              {taskResult.execution_id}
            </p>
          </div>
          <div>
            <span className="text-base-content/50">User</span>
            <p className="inline-flex max-w-full items-center gap-1 truncate">
              <UserRound className="h-3 w-3 flex-shrink-0" />
              <span className="truncate">{formatActorLabel(taskResult)}</span>
            </p>
          </div>
          <div>
            <span className="text-base-content/50">Start</span>
            <p>
              {formatDateTime(taskResult.start_at as string | null | undefined, "MM/dd HH:mm:ss")}
            </p>
          </div>
          <div>
            <span className="text-base-content/50">End</span>
            <p>
              {formatDateTime(taskResult.end_at as string | null | undefined, "MM/dd HH:mm:ss")}
            </p>
          </div>
          <div>
            <span className="text-base-content/50">Elapsed</span>
            <p>{taskResult.elapsed_time != null ? `${taskResult.elapsed_time}s` : "-"}</p>
          </div>
        </div>
      </div>

      <ExecutionTaskProgress status={taskResult.status} note={taskResult.note} />

      <TaskWarningsPanel warnings={taskResult.warnings} className="mb-6" />

      {/* Cross-references: parent and children */}
      {(taskResult.source_task_id ||
        (taskResult.re_executions && taskResult.re_executions.length > 0)) && (
        <div className="bg-base-200/50 rounded-lg p-4 mb-4 space-y-3">
          {/* Parent: re-executed from */}
          {taskResult.source_task_id && (
            <div className="flex items-center gap-2 text-xs">
              <span className="text-base-content/50">
                {taskResult.task_name === "ManualParameterEdit"
                  ? "Corrected from:"
                  : "Created from:"}
              </span>
              <a
                href={`/task-results/${taskResult.source_task_id}`}
                className="font-mono text-primary hover:underline"
              >
                {taskResult.source_task_id.slice(0, 8)}...
                <ExternalLink className="h-3 w-3 inline ml-1" />
              </a>
            </div>
          )}
          {manualCorrections.length > 0 && (
            <div>
              <h3 className="mb-2 flex items-center gap-1.5 text-xs font-medium text-base-content/60">
                <Pencil className="h-3 w-3" />
                Manual corrections ({manualCorrections.length})
              </h3>
              <div className="space-y-1">
                {manualCorrections.map((correction) => (
                  <a
                    key={correction.task_id}
                    href={`/task-results/${correction.task_id}`}
                    className="flex items-center gap-2 rounded-lg border border-success/20 bg-success/5 p-2.5 text-xs transition-colors hover:bg-success/10"
                  >
                    <span className="font-medium">Manual correction</span>
                    <span className="font-mono text-primary">
                      {correction.task_id.slice(0, 8)}...
                    </span>
                    <StatusBadge status={correction.status} />
                    <span className="text-base-content/40">
                      {correction.start_at ? formatRelativeTime(correction.start_at as string) : ""}
                    </span>
                    <ExternalLink className="h-3 w-3 text-base-content/30 ml-auto" />
                  </a>
                ))}
              </div>
            </div>
          )}
          {relatedExecutions.length > 0 && (
            <div>
              <h3 className="mb-2 flex items-center gap-1.5 text-xs font-medium text-base-content/50">
                <RefreshCw className="h-3 w-3" />
                Related executions ({relatedExecutions.length})
              </h3>
              <div className="space-y-1">
                {relatedExecutions.map((execution) => (
                  <a
                    key={execution.task_id}
                    href={`/task-results/${execution.task_id}`}
                    className="flex items-center gap-2 rounded p-2 text-xs transition-colors hover:bg-base-200"
                  >
                    <span className="font-mono text-primary">
                      {execution.task_id.slice(0, 8)}...
                    </span>
                    <span className="badge badge-sm badge-outline">{execution.task_name}</span>
                    <StatusBadge status={execution.status} />
                    <span className="text-base-content/40">
                      {execution.start_at ? formatRelativeTime(execution.start_at as string) : ""}
                    </span>
                    <ExternalLink className="ml-auto h-3 w-3 text-base-content/30" />
                  </a>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {hasTaskArtifactDownloads({
        jsonFigurePaths: taskResult.json_figure_path,
        rawDataPaths: taskResult.raw_data_path,
        imagePaths: taskResult.figure_path,
      }) && (
        <div className="mb-4 rounded-lg bg-base-200/50 p-4">
          <h2 className="mb-3 text-sm font-medium">Artifacts</h2>
          <TaskArtifactDownloads
            jsonFigurePaths={taskResult.json_figure_path}
            rawDataPaths={taskResult.raw_data_path}
            imagePaths={taskResult.figure_path}
          />
        </div>
      )}

      {/* Figure */}
      {((taskResult.figure_path && taskResult.figure_path.length > 0) ||
        (taskResult.json_figure_path && taskResult.json_figure_path.length > 0)) && (
        <div className="mb-4" data-coachmark="task-result-figure" data-task-id={taskId}>
          <FigureStrip className="h-[280px] gap-3 overflow-y-hidden">
            {(taskResult.figure_path ?? []).map((fig, i) => (
              <TaskFigure
                key={i}
                path={fig}
                jsonFigurePath={(taskResult.json_figure_path ?? [])[i]}
                qid={taskResult.qid}
                className="h-full w-auto object-contain rounded flex-shrink-0"
              />
            ))}
          </FigureStrip>
        </div>
      )}

      {/* Parameters */}
      <div className="space-y-4 mb-6">
        {taskResult.input_parameters && Object.keys(taskResult.input_parameters).length > 0 && (
          <ParametersTable
            title="Input Parameters"
            parameters={taskResult.input_parameters as Record<string, unknown>}
            parameterDefinitions={inputParameterDefinitions}
          />
        )}

        {taskResult.output_parameters && Object.keys(taskResult.output_parameters).length > 0 && (
          <div data-coachmark="task-result-metrics" data-task-id={taskId}>
            <ParametersTable
              title="Output Parameters"
              parameters={taskResult.output_parameters as Record<string, unknown>}
            />
          </div>
        )}

        {taskResult.chip_id && REANALYZABLE_TASKS.has(taskResult.task_name) && (
          <SpectroscopyManualCorrection
            chipId={taskResult.chip_id}
            qid={taskResult.qid}
            taskId={taskResult.task_id}
            taskName={taskResult.task_name}
            outputParameters={(taskResult.output_parameters ?? {}) as Record<string, unknown>}
            jsonFigurePaths={taskResult.json_figure_path ?? []}
          />
        )}

        {taskResult.run_parameters && Object.keys(taskResult.run_parameters).length > 0 && (
          <ParametersTable
            title="Run Parameters"
            parameters={taskResult.run_parameters as Record<string, unknown>}
          />
        )}

        <TaskLineageSection
          taskId={taskId}
          executionId={taskResult.execution_id}
          qid={taskResult.qid ?? ""}
          outputParameters={taskResult.output_parameters as Record<string, unknown> | undefined}
          className="mb-4 rounded-lg bg-base-200/50 p-4"
        />

        <TaskMessagePanel
          status={taskResult.status}
          message={taskResult.message}
          stackTrace={taskResult.stack_trace}
          showEmptyFallback
          action={<InvestigateWithAiButton target={failedTaskInvestigation(taskResult)} />}
        />
      </div>

      <TaskResultEvaluations
        taskId={taskId}
        chipId={taskResult.chip_id}
        taskName={taskResult.task_name}
        qid={taskResult.qid}
        executionId={taskResult.execution_id}
      />
      <TaskResultThreads
        taskId={taskId}
        chipId={taskResult.chip_id}
        taskName={taskResult.task_name}
        qid={taskResult.qid}
      />
      <TaskResultMemo taskId={taskId} chipId={taskResult.chip_id} />
    </div>
  );
}
