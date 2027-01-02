import { useId } from "react";

import { TriangleAlert, X } from "lucide-react";

import type { ExecutionGraphNode } from "@/schemas";

import { taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { statusBadgeClass } from "@/features/task-results/TaskResultPreviewSidebar";

import { NodeTaskLoadError, NodeTaskPager, NodeTaskStatusFilter } from "./NodeTaskControls";
import { type NodeTaskView, useNodeTaskPage } from "./useNodeTaskPage";

interface ExecutionDAGGroupPanelProps {
  /** The execution the graph names, not a flow-run alias of it. */
  executionId: string;
  node: ExecutionGraphNode;
  view: NodeTaskView;
  onViewChange: (view: NodeTaskView) => void;
  selectedTaskId: string | null;
  onSelectTask: (taskId: string) => void;
  onClose: () => void;
  /** How often to reload the list while the execution runs. */
  pollInterval: number | false;
}

/**
 * Lists the tasks of one graph node. Only the page on screen is requested, so a call that ran on
 * a thousand qubits opens at once. Give it `key={node.node_id}` so that one node's list never stands
 * in for another's while it loads.
 */
export function ExecutionDAGGroupPanel({
  executionId,
  node,
  view,
  onViewChange,
  selectedTaskId,
  onSelectTask,
  onClose,
  pollInterval,
}: ExecutionDAGGroupPanelProps) {
  const headingId = useId();
  const { list, isError, isPlaceholderData, refetch, status, page, lastPage, ...filter } =
    useNodeTaskPage(executionId, node, view, pollInterval);

  return (
    <section
      aria-labelledby={headingId}
      data-testid="execution-group-panel"
      className="absolute inset-y-0 left-0 z-10 flex w-80 max-w-full flex-col border-r border-base-300 bg-base-100 shadow-lg"
    >
      <div className="flex items-start gap-2 border-b border-base-300 p-3">
        <div className="min-w-0 flex-1">
          <h3 id={headingId} className="truncate text-sm font-medium" title={node.label}>
            {node.label}
          </h3>
          <p className="text-xs text-base-content/60">
            {node.step_id ? `Step ${node.step_id} · ` : ""}
            {node.completed}/{node.total} completed
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-circle"
          aria-label="Close task list"
          onClick={onClose}
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      <NodeTaskStatusFilter
        statuses={filter.statuses}
        statusCounts={filter.statusCounts}
        selected={status}
        onSelect={(next) => onViewChange({ status: next, page: 0 })}
        className="border-b border-base-300 p-3"
      />

      {isError && (
        <NodeTaskLoadError onRetry={() => void refetch()} className="border-b border-base-300" />
      )}

      <ul
        aria-label={`${node.label} tasks`}
        aria-busy={isPlaceholderData}
        className={`min-h-0 flex-1 overflow-y-auto p-2 ${isPlaceholderData ? "opacity-60" : ""}`}
      >
        {list?.items.map((task) => {
          const isSelected = task.task_id === selectedTaskId;
          return (
            <li key={task.task_id} className="flex items-center gap-1">
              <button
                type="button"
                aria-current={isSelected ? "true" : undefined}
                className={`flex min-w-0 flex-1 items-center gap-2 rounded-[var(--radius-field)] px-2 py-1.5 text-left text-sm hover:bg-base-200 ${
                  isSelected ? "bg-base-200 font-medium" : ""
                }`}
                onClick={() => onSelectTask(task.task_id)}
              >
                <span className="min-w-0 flex-1 truncate">
                  {task.qid ? `${task.qid}-${node.label}` : node.label}
                </span>
                {task.warnings?.length ? (
                  <span className="badge badge-warning badge-xs shrink-0 gap-0.5 px-1">
                    <TriangleAlert aria-hidden="true" className="h-2.5 w-2.5" strokeWidth={2.5} />
                    <span className="sr-only">{taskWarningsLabel(task.warnings.length)}</span>
                    <span aria-hidden="true">{task.warnings.length}</span>
                  </span>
                ) : null}
                <span className={`badge badge-sm shrink-0 ${statusBadgeClass(task.status)}`}>
                  {task.status}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {!list && !isError && (
        <p role="status" className="flex items-center gap-2 p-3 text-xs text-base-content/60">
          <span className="loading loading-spinner loading-xs" aria-hidden="true" />
          Loading tasks
        </p>
      )}
      {list?.items.length === 0 && (
        <p className="p-3 text-xs text-base-content/60">No tasks with this status</p>
      )}

      <NodeTaskPager
        list={list}
        page={page}
        lastPage={lastPage}
        onPageChange={(next) => onViewChange({ status, page: next })}
        className="border-t border-base-300 p-3"
      />
    </section>
  );
}
