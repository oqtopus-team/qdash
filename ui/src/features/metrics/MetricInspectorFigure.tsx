import { TaskResultFigure } from "@/features/task-results/TaskResultFigure";

import type { MetricValue } from "./QubitMetricsGrid";

interface MetricInspectorFigureProps {
  /** The selected item's value, or null when it has no data for this metric. */
  metric: Pick<MetricValue, "value" | "task_id"> | null;
  /** Qubit or coupling ID the figure belongs to. */
  figureId: string;
}

/**
 * Figure of the task result behind the inspected metric value, laid out like the chip task
 * inspector's figure. The metric carries only the task ID, so the figure paths load by it.
 */
export function MetricInspectorFigure({ metric, figureId }: MetricInspectorFigureProps) {
  // A blank ID links no result, so it must not reach the task result request.
  const normalizedTaskId = metric?.task_id?.trim() ?? "";
  if (!normalizedTaskId) {
    return (
      <p className="rounded-field border border-dashed border-base-300 px-3 py-6 text-center text-xs text-base-content/60">
        {metric?.value != null ? "No figure for this result" : "No data for this metric"}
      </p>
    );
  }

  return (
    <div className="h-56 overflow-hidden rounded-field border border-base-300 bg-base-100">
      <TaskResultFigure taskId={normalizedTaskId} qid={figureId} className="h-full w-full" fit />
    </div>
  );
}
