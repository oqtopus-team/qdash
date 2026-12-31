import { useMemo, useState } from "react";
import { AppLink } from "@/components/ui/AppLink";
import { ChevronRight, FileText, GitBranch, History, ListTodo } from "lucide-react";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { TaskResultFigure } from "@/features/task-results/TaskResultFigure";
import { DiagnoseTaskWithAi } from "@/features/execution/DiagnoseTaskWithAi";
import { ExecutionTaskProgress } from "@/features/execution/ExecutionTaskProgress";
import { taskRunLabels } from "@/features/execution/executionTopologyTasks";
import { useTaskRowDetail } from "@/features/execution/useTaskRowDetail";
import {
  ExecutionHistoryModalContent,
  type ExecutionHistoryMobileTab,
} from "@/features/task-history/ExecutionHistoryModalContent";
import { LineageButton } from "@/features/provenance/ParameterLineageDialog";
import { TaskResultEvaluations } from "@/features/evaluations/TaskResultEvaluations";
import { TaskResultThreads } from "@/features/forum/TaskResultThreads";
import { InvestigateWithAiButton } from "@/features/chat/InvestigateWithAiButton";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { TaskWarningsBadge, TaskWarningsPanel } from "@/components/ui/TaskWarnings";
import { useChatDock } from "@/contexts/ChatDockContext";
import type { InvestigationTarget, TaskChatContext } from "@/types/agentChat";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";
import { firstPublishedParameter, inExecution, onChip } from "@/lib/provenanceTarget";
import { formatDateTime, formatDateTimeCompact } from "@/lib/utils/datetime";
import {
  TaskDetailsHeader,
  TaskParametersTables,
} from "@/features/task-history/TaskResultDetailParts";

interface ExecutionTaskDetailModalProps {
  isOpen: boolean;
  chipId: string;
  executionId: string;
  executionName?: string;
  /** The execution's status; a task result is diagnosed only once the execution ended. */
  executionStatus?: string | null;
  qid: string;
  /** Rows without files or parameters are completed from their task result when selected. */
  tasks: ChipTaskRow[];
  initialTaskIndex?: number;
  onClose: () => void;
}

/** Badge color of one task's status. */
export function statusBadgeClass(status?: string | null) {
  if (status === "completed") return "badge-success";
  if (status === "failed") return "badge-error";
  if (status === "cancelled") return "badge-neutral";
  return "badge-warning";
}

/** Details of one execution's tasks for a qubit or coupling. */
export function ExecutionTaskDetailModal({
  isOpen,
  chipId,
  executionId,
  executionName,
  executionStatus,
  qid,
  tasks,
  initialTaskIndex = 0,
  onClose,
}: ExecutionTaskDetailModalProps) {
  const [selectedTaskIndex, setSelectedTaskIndex] = useState(initialTaskIndex);
  const [mobileTab, setMobileTab] = useState<ExecutionHistoryMobileTab>("tasks");
  const { openMiniChat } = useChatDock();
  // The dialog has no trigger element, so Radix cannot return the focus itself.
  const [returnFocus] = useState(() =>
    document.activeElement instanceof HTMLElement ? document.activeElement : null,
  );

  const selectedRow = tasks[selectedTaskIndex] ?? null;
  const {
    detail,
    isLoading: isDetailLoading,
    isError: isDetailError,
  } = useTaskRowDetail(selectedRow);
  const selectedTask = useMemo(
    () => selectedRow && { ...selectedRow, ...detail },
    [selectedRow, detail],
  );

  const runLabels = useMemo(() => taskRunLabels(tasks), [tasks]);

  const figures = selectedTask
    ? Array.isArray(selectedTask.figure_path)
      ? selectedTask.figure_path
      : selectedTask.figure_path
        ? [selectedTask.figure_path]
        : []
    : [];

  const jsonFigures = selectedTask
    ? Array.isArray(selectedTask.json_figure_path)
      ? selectedTask.json_figure_path
      : selectedTask.json_figure_path
        ? [selectedTask.json_figure_path]
        : []
    : [];

  const chatContext: TaskChatContext | null = useMemo(() => {
    if (!selectedTask?.task_id) return null;
    return {
      taskName: selectedTask.name || "",
      chipId,
      qid,
      executionId,
      taskId: selectedTask.task_id,
    };
  }, [selectedTask, chipId, qid, executionId]);

  // A failed task is investigated with or without a task result.
  const investigation: InvestigationTarget | null = useMemo(() => {
    if (selectedTask?.status !== "failed" || !executionId) return null;
    return {
      executionId,
      taskId: selectedTask.task_id ?? null,
      taskName: selectedTask.name ?? null,
      qid: selectedTask.qid ?? qid,
      chipId,
    };
  }, [selectedTask, executionId, qid, chipId]);

  const handleSelectTask = (idx: number) => {
    setSelectedTaskIndex(idx);
    setMobileTab("details");
  };

  if (!isOpen) return null;

  const renderExecutionHistory = () => (
    <div className="flex flex-col min-h-0 h-full">
      <div className="mb-3 shrink-0">
        <div className="flex items-center gap-2 mb-1">
          <History className="h-4 w-4 text-primary" />
          <h3 className="text-sm font-medium text-base-content">Execution History</h3>
        </div>
        <p className="text-xs text-base-content/50">Current execution</p>
      </div>
      <div className="flex-1 overflow-y-auto min-h-0">
        <button className="w-full text-left p-3 rounded-lg transition-all border-2 bg-primary text-primary-content border-primary">
          <div className="flex justify-between items-start">
            <div className="min-w-0 flex-1">
              <div className="font-medium text-sm truncate">{executionName || "Execution"}</div>
              <div className="text-xs opacity-70 mt-1 font-mono truncate">{executionId}</div>
              <span className="badge badge-xs mt-1 badge-primary-content">Current</span>
            </div>
            <ChevronRight className="h-4 w-4 opacity-80" />
          </div>
        </button>
      </div>
    </div>
  );

  const renderTasksList = () => (
    <div className="flex flex-col min-h-0 h-full">
      <div className="mb-3 shrink-0">
        <div className="flex items-center gap-2 mb-1">
          <ListTodo className="h-4 w-4 text-base-content/60" />
          <h3 className="text-sm font-medium text-base-content">Tasks in Execution</h3>
        </div>
        <p className="text-xs text-base-content/50 font-mono truncate">{executionId}</p>
      </div>
      <div className="flex-1 overflow-y-auto min-h-0">
        {tasks.length === 0 ? (
          <div className="text-center py-8">
            <ListTodo className="h-8 w-8 mx-auto text-base-content/30 mb-2" />
            <p className="text-sm text-base-content/50">No tasks found for {qid}</p>
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {tasks.map((task, idx) => {
              const isSelected = idx === selectedTaskIndex;
              const runLabel = runLabels.get(task);
              return (
                <button
                  key={`${task.task_id ?? task.name}-${idx}`}
                  onClick={() => handleSelectTask(idx)}
                  className={`w-full text-left p-3 rounded-lg transition-all border-2 ${
                    isSelected
                      ? "bg-secondary text-secondary-content border-secondary"
                      : "bg-base-200 hover:bg-base-300 border-transparent hover:border-secondary/30"
                  }`}
                >
                  <div className="flex justify-between items-start">
                    <div className="min-w-0 flex-1">
                      <div className="font-medium text-sm truncate">{task.name || "Unnamed"}</div>
                      {runLabel && (
                        <div className="text-xs font-mono opacity-70 truncate">{runLabel}</div>
                      )}
                      <div className="text-xs opacity-70 mt-1">
                        {task.start_at ? formatDateTimeCompact(String(task.start_at)) : ""}
                      </div>
                      <div className="mt-1 flex items-center gap-1">
                        <span className={`badge badge-xs ${statusBadgeClass(task.status)}`}>
                          {task.status}
                        </span>
                        <TaskWarningsBadge warnings={task.warnings} />
                      </div>
                    </div>
                    <div className="flex items-center gap-1">
                      <span className="text-xs opacity-60">#{idx + 1}</span>
                      <ChevronRight
                        className={`h-4 w-4 opacity-40 ${isSelected ? "opacity-80" : ""}`}
                      />
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );

  const renderTaskDetails = () => (
    <div className="flex flex-col">
      <TaskDetailsHeader
        position={tasks.length > 0 ? `${selectedTaskIndex + 1} / ${tasks.length}` : null}
        index={selectedTaskIndex}
        total={tasks.length}
        onSelect={handleSelectTask}
      />

      {selectedTask && (
        <ExecutionTaskProgress status={selectedTask.status} note={selectedTask.note} />
      )}

      <div className="h-[280px] bg-base-200 rounded-lg p-3 overflow-x-auto overflow-y-hidden flex items-center justify-start">
        {!selectedTask ? (
          <div className="flex flex-col items-center justify-center text-base-content/40">
            <FileText className="h-12 w-12 mb-3 opacity-30" />
            <p className="text-sm">Select a task to view details</p>
          </div>
        ) : isDetailLoading ? (
          <span className="loading loading-spinner loading-lg" aria-label="Loading figure" />
        ) : figures.length > 0 ? (
          figures.map((figure, idx) => (
            <TaskFigure
              key={idx}
              path={figure}
              jsonFigurePath={jsonFigures[idx]}
              qid={qid}
              className="h-full w-auto object-contain"
            />
          ))
        ) : selectedTask.task_id ? (
          <TaskResultFigure
            taskId={selectedTask.task_id}
            qid={qid}
            className="h-full w-auto object-contain"
          />
        ) : (
          <div className="flex flex-col items-center justify-center text-base-content/40">
            <FileText className="h-12 w-12 mb-3 opacity-30" />
            <p className="text-sm">No figure available for this task</p>
          </div>
        )}
      </div>

      {selectedTask && (
        <div className="mt-2 text-xs text-base-content/60 space-y-1 bg-base-200 p-3 rounded-lg">
          {selectedTask.name && (
            <div className="flex items-center gap-2">
              <span className="font-medium">Task Name:</span>
              <span className="font-mono">{selectedTask.name}</span>
            </div>
          )}
          {selectedTask.invocation?.call_id && (
            <div className="flex items-center gap-2">
              <span className="font-medium">Call:</span>
              <span className="font-mono truncate">
                {selectedTask.invocation.step_id
                  ? `${selectedTask.invocation.step_id}.${selectedTask.invocation.call_id}`
                  : selectedTask.invocation.call_id}
              </span>
            </div>
          )}
          <div className="flex items-center gap-2">
            <span className="font-medium">Execution ID:</span>
            <span className="font-mono truncate">{executionId}</span>
          </div>
          {selectedTask.task_id && (
            <div className="flex items-center gap-2">
              <span className="font-medium">Task ID:</span>
              <AppLink
                href={`/task-results/${selectedTask.task_id}`}
                className="font-mono truncate link link-primary"
              >
                {selectedTask.task_id}
              </AppLink>
            </div>
          )}
          {selectedTask.start_at != null && (
            <div className="flex items-center gap-2">
              <span className="font-medium">Start:</span>
              <span>{formatDateTime(String(selectedTask.start_at))}</span>
            </div>
          )}
          {selectedTask.end_at != null && (
            <div className="flex items-center gap-2">
              <span className="font-medium">End:</span>
              <span>{formatDateTime(String(selectedTask.end_at))}</span>
            </div>
          )}
          <div className="pt-2 mt-2 border-t border-base-300 flex items-center gap-2 flex-wrap">
            <LineageButton
              target={onChip(
                inExecution(
                  firstPublishedParameter(
                    qid,
                    selectedTask.output_parameters,
                    selectedTask.input_parameters,
                  ),
                  executionId,
                ),
                chipId,
              )}
              className="btn btn-xs btn-outline"
            >
              <GitBranch data-icon="inline-start" />
              Lineage
            </LineageButton>
          </div>
        </div>
      )}

      <TaskWarningsPanel warnings={selectedTask?.warnings} className="mt-2" />

      {investigation && (
        <TaskMessagePanel
          status={selectedTask?.status}
          message={selectedTask?.message}
          showEmptyFallback
          className="mt-2"
          action={<InvestigateWithAiButton target={investigation} surface="mini" />}
        />
      )}

      {selectedTask?.task_id && executionId && (
        <DiagnoseTaskWithAi
          key={selectedTask.task_id}
          executionId={executionId}
          qid={selectedTask.qid ?? qid}
          taskId={selectedTask.task_id}
          taskName={selectedTask.name ?? undefined}
          executionStatus={executionStatus}
          flagged={selectedTask.status === "failed" || (selectedTask.warnings?.length ?? 0) > 0}
        />
      )}

      {isDetailError && (
        <p role="alert" className="mt-2 rounded-lg bg-error/10 p-3 text-xs">
          The parameters of this task could not be loaded
        </p>
      )}

      {selectedTask && (
        <TaskParametersTables task={selectedTask} className="flex flex-col gap-2 mt-2 mb-6" />
      )}

      {/* AI evaluations of this result, requested the same way as from the chip page */}
      {selectedTask?.task_id && (
        <TaskResultEvaluations
          taskId={selectedTask.task_id}
          chipId={chipId}
          taskName={selectedTask.name || undefined}
          qid={qid}
          executionId={executionId || undefined}
          onChat={chatContext ? () => openMiniChat(chatContext) : undefined}
        />
      )}

      {selectedTask?.task_id && <TaskResultThreads taskId={selectedTask.task_id} />}
    </div>
  );

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        className="max-sm:top-auto max-sm:bottom-0 max-sm:translate-y-0 max-sm:rounded-b-none w-full max-w-[112rem] h-[90vh] sm:h-[95vh] p-0 !overflow-hidden flex flex-col"
        onCloseAutoFocus={(event) => {
          if (!returnFocus?.isConnected) return;
          event.preventDefault();
          returnFocus.focus({ preventScroll: true });
        }}
      >
        <div className="px-4 sm:px-6 py-3 sm:py-4 border-b border-base-300 flex items-center justify-between">
          <div className="min-w-0 flex-1">
            <DialogTitle className="text-sm font-medium truncate">
              {selectedTask?.name || "Task Details"}
            </DialogTitle>
            <DialogDescription className="text-sm text-base-content/70 mt-0.5 sm:mt-1">
              {qid.includes("-") ? "Coupling" : "QID"} {qid}
            </DialogDescription>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="btn btn-sm btn-circle btn-ghost flex-shrink-0"
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        <div className="flex-1 min-h-0 overflow-hidden p-3 sm:p-6">
          <ExecutionHistoryModalContent
            mobileTab={mobileTab}
            onMobileTabChange={setMobileTab}
            history={renderExecutionHistory()}
            tasks={renderTasksList()}
            details={renderTaskDetails()}
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}
