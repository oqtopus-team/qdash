import { useId, useState } from "react";

import { ArrowUpRight, ChevronRight, TriangleAlert, UserRound } from "lucide-react";

import type { ExecutionGraphNode, ExecutionGraphResponse, TaskResultListItem } from "@/schemas";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { AppLink } from "@/components/ui/AppLink";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { TaskWarningsBadge, taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { statusBadgeClass } from "@/features/task-results/TaskResultPreviewSidebar";
import { useBrowseTaskResult } from "@/hooks/useBrowseQueries";
import { taskResultPollInterval } from "@/lib/executionPolling";
import { formatDateTime } from "@/lib/utils/datetime";

import {
  formatActorLabel,
  getStatusBorderStyle,
  getStatusIcon,
  getStatusLabel,
} from "./ExecutionListCard";
import { ExecutionTaskProgress } from "./ExecutionTaskProgress";
import { NodeTaskLoadError, NodeTaskPager, NodeTaskStatusFilter } from "./NodeTaskControls";
import { nodeStatusCounts, orderedStatuses } from "./executionDagGroups";
import { type NodeTaskView, useNodeTaskPage } from "./useNodeTaskPage";

interface ExecutionSidebarTaskListProps {
  graph: ExecutionGraphResponse;
  /** How often to reload the open call's tasks while the execution runs. */
  pollInterval: number | false;
}

/**
 * The execution's tasks, one row per planned call, so its length follows the plan and not the
 * number of qubits. Opening a call reads one page of its tasks; opening a task reads its result.
 * Give it a `key` of the execution, so that another execution starts with every call closed.
 */
export function ExecutionSidebarTaskList({ graph, pollInterval }: ExecutionSidebarTaskListProps) {
  const [openNodeId, setOpenNodeId] = useState<string | null>(null);

  if (graph.nodes.length === 0) {
    return (
      <p className="text-sm text-base-content/60">
        {pollInterval === false ? "No tasks were recorded" : "Waiting for the first task"}
      </p>
    );
  }
  return (
    <ul aria-label="Task calls" className="space-y-2">
      {graph.nodes.map((node) => (
        <CallRow
          key={node.node_id}
          executionId={graph.execution_id}
          node={node}
          isOpen={node.node_id === openNodeId}
          onToggle={() => setOpenNodeId(node.node_id === openNodeId ? null : node.node_id)}
          pollInterval={pollInterval}
        />
      ))}
    </ul>
  );
}

function StatusBadge({ status }: { status: string }) {
  const Icon = getStatusIcon(status);
  return (
    <span className={`badge badge-sm shrink-0 gap-1 ${statusBadgeClass(status)}`}>
      <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      {getStatusLabel(status)}
    </span>
  );
}

function CallRow({
  executionId,
  node,
  isOpen,
  onToggle,
  pollInterval,
}: {
  executionId: string;
  node: ExecutionGraphNode;
  isOpen: boolean;
  onToggle: () => void;
  pollInterval: number | false;
}) {
  const contentId = useId();
  const counts = nodeStatusCounts(node);
  // The completed count already stands in the total, and a lone task's status in its badge.
  const otherStatuses =
    node.total > 1 ? orderedStatuses(counts).filter((status) => status !== "completed") : [];

  return (
    <li
      className={`overflow-hidden rounded-box border border-base-300 bg-base-100 ${getStatusBorderStyle(node.status)}`}
    >
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={isOpen ? contentId : undefined}
        className="flex w-full cursor-pointer items-start gap-2 p-3 text-left hover:bg-base-200/50 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
        onClick={onToggle}
      >
        <ChevronRight
          className={`mt-0.5 h-4 w-4 shrink-0 text-base-content/60 ${isOpen ? "rotate-90" : ""}`}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1">
          <span className="flex items-start justify-between gap-2">
            <span className="min-w-0 truncate text-sm font-medium" title={node.label}>
              {node.label}
            </span>
            <StatusBadge status={node.status} />
          </span>
          <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-base-content/60">
            {node.step_id && <span className="break-all">Step {node.step_id}</span>}
            <span className="tabular-nums">
              {node.completed}/{node.total} completed
            </span>
            {otherStatuses.map((status) => (
              <span
                key={status}
                className={`badge badge-xs tabular-nums ${statusBadgeClass(status)}`}
              >
                {counts[status]} {status}
              </span>
            ))}
            {node.warning_count > 0 && (
              <span className="badge badge-warning badge-xs gap-0.5">
                <TriangleAlert className="h-2.5 w-2.5" strokeWidth={2.5} aria-hidden="true" />
                <span className="sr-only">{taskWarningsLabel(node.warning_count)}</span>
                <span aria-hidden="true">{node.warning_count}</span>
              </span>
            )}
            {node.elapsed_time && <span className="tabular-nums">{node.elapsed_time}</span>}
          </span>
        </span>
      </button>
      {isOpen && (
        <div id={contentId} className="border-t border-base-300 p-2 sm:p-3">
          <CallTasks executionId={executionId} node={node} pollInterval={pollInterval} />
        </div>
      )}
    </li>
  );
}

/** One page of the call's tasks; mounted only while the call is open. */
function CallTasks({
  executionId,
  node,
  pollInterval,
}: {
  executionId: string;
  node: ExecutionGraphNode;
  pollInterval: number | false;
}) {
  const [view, setView] = useState<NodeTaskView>({ status: null, page: 0 });
  const [openTaskId, setOpenTaskId] = useState<string | null>(null);
  const { list, isError, isPlaceholderData, refetch, status, page, lastPage, ...filter } =
    useNodeTaskPage(executionId, node, view, pollInterval);

  const changeView = (next: NodeTaskView) => {
    setView(next);
    setOpenTaskId(null);
  };

  return (
    <div className="space-y-2">
      {(filter.statuses.length > 1 || status !== null) && (
        <NodeTaskStatusFilter
          statuses={filter.statuses}
          statusCounts={filter.statusCounts}
          selected={status}
          onSelect={(next) => changeView({ status: next, page: 0 })}
        />
      )}
      {isError && <NodeTaskLoadError onRetry={() => void refetch()} className="rounded-field" />}
      {!list && !isError && (
        <p role="status" className="flex items-center gap-2 p-1 text-xs text-base-content/60">
          <span className="loading loading-spinner loading-xs" aria-hidden="true" />
          Loading tasks
        </p>
      )}
      {list?.items.length === 0 && (
        <p className="p-1 text-xs text-base-content/60">No tasks to show</p>
      )}
      {list && list.items.length > 0 && (
        <ul
          aria-label={`${node.label} tasks`}
          aria-busy={isPlaceholderData}
          className={`divide-y divide-base-300 ${isPlaceholderData ? "opacity-60" : ""}`}
        >
          {list.items.map((task) => (
            <TaskRow
              key={task.task_id}
              task={task}
              isOpen={task.task_id === openTaskId}
              onToggle={() => setOpenTaskId(task.task_id === openTaskId ? null : task.task_id)}
            />
          ))}
        </ul>
      )}
      {lastPage > 0 && (
        <NodeTaskPager
          list={list}
          page={page}
          lastPage={lastPage}
          onPageChange={(next) => changeView({ status, page: next })}
        />
      )}
    </div>
  );
}

function TaskRow({
  task,
  isOpen,
  onToggle,
}: {
  task: TaskResultListItem;
  isOpen: boolean;
  onToggle: () => void;
}) {
  const contentId = useId();
  const title = task.qid ? `${task.qid}-${task.task_name}` : task.task_name;
  return (
    <li className={isOpen ? "bg-primary/5" : ""}>
      {/* The toggle's ::after covers the row; the link and the warnings sit above it. */}
      <div className="relative flex items-start gap-2 p-2 hover:bg-base-200/50">
        <button
          type="button"
          aria-expanded={isOpen}
          aria-controls={isOpen ? contentId : undefined}
          aria-label={`Details of ${title}`}
          className="mt-0.5 shrink-0 cursor-pointer text-base-content/60 after:absolute after:inset-0 focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-primary"
          onClick={onToggle}
        >
          <ChevronRight className={`h-4 w-4 ${isOpen ? "rotate-90" : ""}`} aria-hidden="true" />
        </button>
        <div className="min-w-0 flex-1">
          <div className="flex items-start justify-between gap-2">
            <AppLink
              href={`/task-results/${task.task_id}`}
              className="relative z-10 inline-flex min-w-0 items-center gap-1 text-sm font-medium hover:text-primary"
            >
              <span className="truncate">{title}</span>
              <ArrowUpRight className="h-3.5 w-3.5 shrink-0 opacity-50" aria-hidden="true" />
            </AppLink>
            <span className="flex shrink-0 items-center gap-1">
              <TaskWarningsBadge warnings={task.warnings} className="relative z-10" />
              <StatusBadge status={task.status} />
            </span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-base-content/60">
            <span>{task.start_at ? formatDateTime(task.start_at) : "N/A"}</span>
            {task.elapsed_time && <span className="tabular-nums">{task.elapsed_time}</span>}
            <span className="inline-flex items-center gap-1">
              <UserRound className="h-3 w-3" aria-hidden="true" />
              {formatActorLabel(task)}
            </span>
          </div>
        </div>
      </div>
      {isOpen && (
        <div id={contentId} className="space-y-3 p-2 pt-0">
          <TaskDetail taskId={task.task_id} />
        </div>
      )}
    </li>
  );
}

/** The parts of a task only its full result has; mounted only while the task is open. */
function TaskDetail({ taskId }: { taskId: string }) {
  const { data, isError } = useBrowseTaskResult(taskId, {
    refetchInterval: (query) => taskResultPollInterval(query.state.data?.data.status),
  });
  const result = data?.data;
  if (!result) {
    return isError ? (
      <p role="alert" className="rounded-field bg-error/10 px-3 py-2 text-xs">
        The task result could not be loaded
      </p>
    ) : (
      <p role="status" className="flex items-center gap-2 text-xs text-base-content/60">
        <span className="loading loading-spinner loading-xs" aria-hidden="true" />
        Loading task result
      </p>
    );
  }

  const figures = result.figure_path;
  return (
    <>
      <ExecutionTaskProgress status={result.status} note={result.note} />
      <TaskMessagePanel status={result.status} message={result.message} />
      {figures.length === 0 && (
        <p className="text-sm italic text-base-content/60">No figure available</p>
      )}
      {figures.map((path, index) => (
        <figure key={path}>
          <figcaption className="mb-1 text-sm font-medium">
            {figures.length > 1 ? `Figure ${index + 1}` : "Figure"}
          </figcaption>
          <TaskFigure
            path={path}
            qid={result.qid}
            className="h-auto max-h-[50vh] w-full rounded border object-contain sm:max-h-[60vh]"
          />
        </figure>
      ))}
    </>
  );
}
