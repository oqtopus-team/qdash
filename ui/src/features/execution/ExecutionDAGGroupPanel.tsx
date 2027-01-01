import { useId } from "react";

import { keepPreviousData } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, RotateCw, TriangleAlert, X } from "lucide-react";

import type { ExecutionGraphNode } from "@/schemas";

import { taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { statusBadgeClass } from "@/features/task-results/TaskResultPreviewSidebar";
import { useBrowseTaskResultList } from "@/hooks/useBrowseQueries";

import {
  nodeStatusCount,
  nodeStatusCounts,
  nodeTaskResultsParams,
  orderedStatuses,
} from "./executionDagGroups";

const GROUP_PANEL_PAGE_SIZE = 50;

/** What the panel lists: one page of the tasks with `status`, or of every task when null. */
export interface GroupPanelView {
  status: string | null;
  page: number;
}

interface ExecutionDAGGroupPanelProps {
  /** The execution the graph names, not a flow-run alias of it. */
  executionId: string;
  node: ExecutionGraphNode;
  view: GroupPanelView;
  onViewChange: (view: GroupPanelView) => void;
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
  const filterName = useId();
  // A status no task has any longer, after the graph refreshed, shows every task again.
  const activeFilter =
    view.status !== null && nodeStatusCount(node, view.status) !== 0 ? view.status : null;

  const requestedPage = view.status === activeFilter ? view.page : 0;
  const graphTotal = activeFilter === null ? node.total : nodeStatusCount(node, activeFilter);
  const lastPage = (total: number) => Math.max(0, Math.ceil(total / GROUP_PANEL_PAGE_SIZE) - 1);
  const page = graphTotal === null ? requestedPage : Math.min(requestedPage, lastPage(graphTotal));
  const openPage = (nextPage: number) => onViewChange({ status: activeFilter, page: nextPage });
  const filterBy = (status: string | null) => onViewChange({ status, page: 0 });

  const { data, isError, isPlaceholderData, refetch } = useBrowseTaskResultList(
    {
      ...nodeTaskResultsParams(executionId, node),
      status: activeFilter ?? undefined,
      skip: page * GROUP_PANEL_PAGE_SIZE,
      limit: GROUP_PANEL_PAGE_SIZE,
    },
    // The previous page stays until the next one arrives.
    { refetchInterval: pollInterval, placeholderData: keepPreviousData },
  );
  const list = data?.data;
  const statusCounts = list?.status_counts ?? nodeStatusCounts(node);
  const statuses = orderedStatuses(statusCounts);
  if (activeFilter !== null && !statuses.includes(activeFilter)) statuses.push(activeFilter);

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

      <div
        role="radiogroup"
        aria-label="Filter by status"
        className="filter border-b border-base-300 p-3"
      >
        <input
          type="radio"
          name={filterName}
          // `.btn` would print the whole label in this square, over DaisyUI's own "×".
          className="btn btn-xs btn-square filter-reset after:content-['×']"
          aria-label="All statuses"
          // DaisyUI shows the reset only while a status is picked, so it is never checked itself.
          checked={false}
          onChange={() => filterBy(null)}
        />
        {statuses.map((status) => (
          <input
            key={status}
            type="radio"
            name={filterName}
            className="btn btn-xs"
            aria-label={`${status} (${statusCounts[status] ?? 0})`}
            checked={activeFilter === status}
            onChange={() => filterBy(status)}
          />
        ))}
      </div>

      {isError && (
        <div
          role="alert"
          className="flex items-center justify-between gap-2 border-b border-base-300 bg-error/10 p-3 text-xs"
        >
          <span>Could not load the tasks.</span>
          <button type="button" className="btn btn-xs" onClick={() => void refetch()}>
            <RotateCw data-icon="inline-start" aria-hidden="true" />
            Retry
          </button>
        </div>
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

      <div className="flex items-center justify-between gap-2 border-t border-base-300 p-3">
        <span className="text-xs text-base-content/60" aria-live="polite">
          {list &&
            (list.items.length === 0
              ? "0 tasks"
              : `${list.skip + 1}–${list.skip + list.items.length} of ${list.total}`)}
        </span>
        <div className="join">
          <button
            type="button"
            className="btn btn-xs btn-square join-item"
            aria-label="Previous page"
            disabled={page === 0}
            onClick={() => openPage(page - 1)}
          >
            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn btn-xs btn-square join-item"
            aria-label="Next page"
            disabled={page >= lastPage(graphTotal ?? list?.total ?? 0)}
            onClick={() => openPage(page + 1)}
          >
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      </div>
    </section>
  );
}
