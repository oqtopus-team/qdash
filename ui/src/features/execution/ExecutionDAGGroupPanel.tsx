import { useId, useMemo, useState } from "react";

import { ChevronLeft, ChevronRight, TriangleAlert, X } from "lucide-react";

import { statusBadgeClass } from "@/features/task-results/TaskResultPreviewSidebar";
import { taskWarningsLabel } from "@/components/ui/TaskWarnings";

import { GROUP_STATUS_ORDER, type ExecutionTaskGroup } from "./executionDagGroups";

const GROUP_PANEL_PAGE_SIZE = 50;

function orderedStatuses(statusCounts: ReadonlyMap<string, number>): string[] {
  const known = GROUP_STATUS_ORDER.filter((status) => statusCounts.has(status));
  const others = [...statusCounts.keys()].filter((status) => !GROUP_STATUS_ORDER.includes(status));
  return [...known, ...others];
}

interface ExecutionDAGGroupPanelProps {
  group: ExecutionTaskGroup;
  selectedTaskId: string | null;
  onSelectTask: (taskId: string) => void;
  onClose: () => void;
}

/**
 * Lists the runs of one grouped graph node. Only one page of runs is rendered, so a group of a
 * thousand qubits opens at once. Remount it with `key={group.key}` to reset the filter and page.
 */
export function ExecutionDAGGroupPanel({
  group,
  selectedTaskId,
  onSelectTask,
  onClose,
}: ExecutionDAGGroupPanelProps) {
  const headingId = useId();
  const filterName = useId();
  const [statusFilter, setStatusFilter] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  // A status no run has any longer, after the runs refreshed, shows every run again.
  const activeFilter =
    statusFilter !== null && group.statusCounts.get(statusFilter) ? statusFilter : null;

  const filteredTasks = useMemo(
    () =>
      activeFilter === null
        ? group.tasks
        : group.tasks.filter((task) => task.status === activeFilter),
    [group.tasks, activeFilter],
  );
  const pageCount = Math.max(1, Math.ceil(filteredTasks.length / GROUP_PANEL_PAGE_SIZE));
  const currentPage = Math.min(page, pageCount - 1);
  const firstIndex = currentPage * GROUP_PANEL_PAGE_SIZE;
  const pageTasks = filteredTasks.slice(firstIndex, firstIndex + GROUP_PANEL_PAGE_SIZE);
  const statuses = orderedStatuses(group.statusCounts);

  const applyFilter = (status: string | null) => {
    setStatusFilter(status);
    setPage(0);
  };

  return (
    <section
      aria-labelledby={headingId}
      data-testid="execution-group-panel"
      className="absolute inset-y-0 left-0 z-10 flex w-80 max-w-full flex-col border-r border-base-300 bg-base-100 shadow-lg"
    >
      <div className="flex items-start gap-2 border-b border-base-300 p-3">
        <div className="min-w-0 flex-1">
          <h3 id={headingId} className="truncate text-sm font-medium" title={group.label}>
            {group.label}
          </h3>
          <p className="text-xs text-base-content/60">
            {group.stepId ? `Step ${group.stepId} · ` : ""}
            {group.completed}/{group.tasks.length} completed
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
          className="btn btn-xs btn-square filter-reset"
          aria-label="All statuses"
          // DaisyUI shows the reset only while a status is picked, so it is never checked itself.
          checked={false}
          onChange={() => applyFilter(null)}
        />
        {statuses.map((status) => (
          <input
            key={status}
            type="radio"
            name={filterName}
            className="btn btn-xs"
            aria-label={`${status} (${group.statusCounts.get(status) ?? 0})`}
            checked={activeFilter === status}
            onChange={() => applyFilter(status)}
          />
        ))}
      </div>

      <ul aria-label={`${group.label} tasks`} className="min-h-0 flex-1 overflow-y-auto p-2">
        {pageTasks.map((task) => {
          const isSelected = task.task_id === selectedTaskId;
          return (
            <li key={task.task_id}>
              <button
                type="button"
                aria-current={isSelected ? "true" : undefined}
                className={`flex w-full items-center gap-2 rounded-[var(--radius-field)] px-2 py-1.5 text-left text-sm hover:bg-base-200 ${
                  isSelected ? "bg-base-200 font-medium" : ""
                }`}
                onClick={() => onSelectTask(task.task_id)}
              >
                <span className="min-w-0 flex-1 truncate">{task.name}</span>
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
      {pageTasks.length === 0 && (
        <p className="p-3 text-xs text-base-content/60">No tasks with this status</p>
      )}

      <div className="flex items-center justify-between gap-2 border-t border-base-300 p-3">
        <span className="text-xs text-base-content/60" aria-live="polite">
          {filteredTasks.length === 0
            ? "0 tasks"
            : `${firstIndex + 1}–${firstIndex + pageTasks.length} of ${filteredTasks.length}`}
        </span>
        <div className="join">
          <button
            type="button"
            className="btn btn-xs btn-square join-item"
            aria-label="Previous page"
            disabled={currentPage === 0}
            onClick={() => setPage(currentPage - 1)}
          >
            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn btn-xs btn-square join-item"
            aria-label="Next page"
            disabled={currentPage >= pageCount - 1}
            onClick={() => setPage(currentPage + 1)}
          >
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      </div>
    </section>
  );
}
