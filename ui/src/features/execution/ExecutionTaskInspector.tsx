import { useId } from "react";

import { Keyboard, ListTodo, X } from "lucide-react";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { TaskParameterList } from "@/components/ui/TaskParameterList";
import { TaskWarningsPanel } from "@/components/ui/TaskWarnings";
import { statusBadgeClass } from "@/features/execution/ExecutionTaskDetailModal";
import { type TopologyMode, taskRunLabels } from "@/features/execution/executionTopologyTasks";
import { firstFigurePath } from "@/lib/utils/executionFiles";
import { useTaskRowDetail } from "@/features/execution/useTaskRowDetail";
import type { EntityTaskRows } from "@/features/execution/useEntityTaskRows";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

interface ExecutionTaskInspectorProps {
  topologyMode: TopologyMode;
  /** Qubit ID or unordered `low-high` coupling ID. */
  entityId: string;
  /** Status of the entity on the canvas: the worst one of `tasks`. */
  status: string | undefined;
  /** The entity's runs of the selected occurrence; the first supplies the figure and outputs. */
  tasks: ChipTaskRow[];
  /** What could be read of the tasks the entity ran in this execution. */
  entity: EntityTaskRows;
  onOpenDetails: () => void;
  onClose: () => void;
}

/**
 * Side panel for the qubit or coupling selected on the execution topology canvas: a digest of
 * the selected occurrence, with a button that opens the details of all the entity's tasks. It
 * stays open while the arrow keys step the selection.
 */
export function ExecutionTaskInspector({
  topologyMode,
  entityId,
  status,
  tasks,
  entity,
  onOpenDetails,
  onClose,
}: ExecutionTaskInspectorProps) {
  const outputsHeadingId = useId();
  const isCoupling = topologyMode === "2q";
  const { tasks: entityTasks, isLoading: entityTasksLoading, isError: isIncomplete } = entity;
  const shownTotal = entity.total ?? entityTasks.length;
  const { detail, isLoading, isError } = useTaskRowDetail(tasks[0]);
  const task = { ...tasks[0], ...detail };
  const runLabels = taskRunLabels(entityTasks);
  const entityTask = entityTasks.find((run) => run.task_id === task.task_id);
  const runLabel = entityTask && runLabels.get(entityTask);
  const figurePath = firstFigurePath(task.figure_path);
  const outputParameters = task.output_parameters ?? {};
  const messageTask =
    tasks.find((run) => run.status === "failed" && run.message) ?? tasks.find((run) => run.message);
  const warnings = tasks.flatMap((run) => run.warnings ?? []);

  return (
    <aside
      aria-label={`${isCoupling ? "Coupling" : "Qubit"} ${entityId} inspector`}
      // Block flow, not a flex column: a capped flex column would shrink its overflow-hidden
      // sections, such as the warnings, to slivers instead of scrolling.
      className="min-w-0 space-y-4 rounded-box border border-base-300 bg-base-100 p-4 lg:max-h-[min(70vh,720px)] lg:overflow-y-auto"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="badge badge-primary font-medium tabular-nums">
            {isCoupling ? entityId : `Q${entityId}`}
          </span>
          <span className={`badge badge-sm ${statusBadgeClass(status)}`}>
            {status || "unknown"}
          </span>
          {tasks.length > 1 && (
            <span className="badge badge-ghost badge-sm tabular-nums">{tasks.length} tasks</span>
          )}
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-square"
          aria-label="Close inspector"
          onClick={onClose}
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>

      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
        <dt className="text-base-content/60">Task</dt>
        <dd className="font-medium break-words">
          {task.name || "Unnamed"}
          {runLabel && <span className="font-mono text-base-content/70"> {runLabel}</span>}
        </dd>
        {tasks.length > 1 && (
          <>
            <dt className="text-base-content/60">Runs</dt>
            <dd className="flex flex-col gap-1">
              {tasks.map((run, index) => (
                <span key={run.task_id ?? index} className="flex items-center gap-2 tabular-nums">
                  {run.qid}
                  <span className={`badge badge-xs ${statusBadgeClass(run.status)}`}>
                    {run.status || "unknown"}
                  </span>
                  {run === tasks[0] && <span className="text-base-content/60">shown below</span>}
                </span>
              ))}
            </dd>
          </>
        )}
        <dt className="text-base-content/60">In execution</dt>
        <dd className="tabular-nums">
          {entityTasksLoading ? (
            "Loading tasks"
          ) : isIncomplete && entity.total === null ? (
            "Number of tasks unknown"
          ) : (
            <>
              {shownTotal} {shownTotal === 1 ? "task" : "tasks"} on this{" "}
              {isCoupling ? "coupling" : "qubit"}
            </>
          )}
        </dd>
      </dl>

      {isIncomplete && (
        <p role="alert" className="rounded-field bg-error/10 px-3 py-2 text-xs">
          Some tasks of this {isCoupling ? "coupling" : "qubit"} could not be loaded. Only the{" "}
          {entityTasks.length} loaded {entityTasks.length === 1 ? "task is" : "tasks are"} listed.
        </p>
      )}
      {entity.isTruncated && (
        <p role="note" className="rounded-field bg-warning/10 px-3 py-2 text-xs">
          Only {entityTasks.length} of {shownTotal} tasks are listed. Open Task Results to see the
          others.
        </p>
      )}

      {isLoading ? (
        <p
          role="status"
          className="flex h-56 items-center justify-center gap-2 rounded-field border border-base-300 text-xs text-base-content/60"
        >
          <span className="loading loading-spinner loading-xs" aria-hidden="true" />
          Loading figure and parameters
        </p>
      ) : isError ? (
        <p role="alert" className="rounded-field bg-error/10 px-3 py-6 text-center text-xs">
          The figure and parameters could not be loaded
        </p>
      ) : figurePath ? (
        <div className="h-56 overflow-hidden rounded-field border border-base-300 bg-base-100">
          <TaskFigure
            path={figurePath}
            jsonFigurePath={firstFigurePath(task.json_figure_path)}
            qid={entityId}
            className="h-full w-full"
            fit
          />
        </div>
      ) : (
        <p className="rounded-field border border-dashed border-base-300 px-3 py-6 text-center text-xs text-base-content/60">
          No figure for this result
        </p>
      )}

      <button
        type="button"
        className="btn btn-primary btn-sm w-full"
        disabled={entityTasksLoading}
        onClick={onOpenDetails}
      >
        <ListTodo data-icon="inline-start" aria-hidden="true" />
        {entityTasks.length > 1
          ? `${isIncomplete || entity.isTruncated ? "Loaded" : "All"} Tasks (${entityTasks.length})`
          : "Task Details"}
      </button>

      <TaskMessagePanel status={messageTask?.status} message={messageTask?.message} />
      <TaskWarningsPanel warnings={warnings} />

      {Object.keys(outputParameters).length > 0 && (
        <section aria-labelledby={outputsHeadingId} className="min-w-0">
          <h3 id={outputsHeadingId} className="mb-1 text-xs font-medium">
            Output parameters
          </h3>
          <TaskParameterList parameters={outputParameters} label="Output parameters" />
        </section>
      )}

      <p className="flex items-center gap-1.5 text-xs text-base-content/60">
        <Keyboard className="size-3.5 shrink-0" aria-hidden="true" />
        Arrow keys to step between {isCoupling ? "couplings" : "qubits"}, Enter for details
      </p>
    </aside>
  );
}
