import { useId } from "react";

import { Keyboard, ListTodo, X } from "lucide-react";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { TaskParameterList } from "@/components/ui/TaskParameterList";
import { TaskWarningsPanel } from "@/components/ui/TaskWarnings";
import { statusBadgeClass } from "@/features/execution/ExecutionTaskDetailModal";
import { type TopologyMode, taskRunLabels } from "@/features/execution/executionTopologyTasks";
import { firstFigurePath } from "@/lib/utils/executionFiles";
import type { Task } from "@/schemas";

interface ExecutionTaskInspectorProps {
  topologyMode: TopologyMode;
  /** Qubit ID or unordered `low-high` coupling ID. */
  entityId: string;
  /** Status of the entity on the canvas: the worst one of `tasks`. */
  status: string | undefined;
  /** The entity's runs of the selected occurrence; the first supplies the figure and outputs. */
  tasks: Task[];
  /** Every task the entity ran in this execution. */
  entityTasks: Task[];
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
  entityTasks,
  onOpenDetails,
  onClose,
}: ExecutionTaskInspectorProps) {
  const outputsHeadingId = useId();
  const isCoupling = topologyMode === "2q";
  const task = tasks[0];
  const runLabel = taskRunLabels(entityTasks).get(task);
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
                  {run === task && <span className="text-base-content/60">shown below</span>}
                </span>
              ))}
            </dd>
          </>
        )}
        <dt className="text-base-content/60">In execution</dt>
        <dd className="tabular-nums">
          {entityTasks.length} {entityTasks.length === 1 ? "task" : "tasks"} on this{" "}
          {isCoupling ? "coupling" : "qubit"}
        </dd>
      </dl>

      {figurePath ? (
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

      <button type="button" className="btn btn-primary btn-sm w-full" onClick={onOpenDetails}>
        <ListTodo data-icon="inline-start" aria-hidden="true" />
        {entityTasks.length > 1 ? `All Tasks (${entityTasks.length})` : "Task Details"}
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
