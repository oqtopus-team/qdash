import { useGetTaskResult } from "@/client/task/task";
import { TaskInspectorDetails } from "@/features/chip/TaskInspectorDetails";

import type { MetricValue } from "./QubitMetricsGrid";

/** The ID of the task that produced a metric value, or "" when it has none. */
export function metricTaskId(metric: MetricValue | null): string {
  return metric?.task_id?.trim() ?? "";
}

interface MetricInspectorTaskDetailsProps {
  /** The selected target's value, or null when it has no data for this metric. */
  metric: MetricValue | null;
  /** ID the figures belong to, such as "12" or "0-1". */
  figureId: string;
}

/**
 * Details of the task result behind a metric value for the metrics inspector: timing, message,
 * figures, warnings, and parameters. The metrics API carries only the task ID, so the result is
 * loaded here; a value without a task ID makes no request.
 */
export function MetricInspectorTaskDetails({ metric, figureId }: MetricInspectorTaskDetailsProps) {
  const taskId = metricTaskId(metric);
  const { data: response, isLoading } = useGetTaskResult(taskId, {
    query: { enabled: taskId.length > 0 },
  });
  const taskResult = response?.data;

  if (!taskId) {
    // A status, so stepping onto an empty target with the arrow keys announces why.
    return (
      <p
        role="status"
        className="rounded-field border border-dashed border-base-300 px-3 py-6 text-center text-xs text-base-content/60"
      >
        {metric?.value != null ? "No figure for this result" : "No data for this metric"}
      </p>
    );
  }

  if (taskResult) {
    return (
      <TaskInspectorDetails taskName={taskResult.task_name} task={taskResult} figureId={figureId} />
    );
  }

  if (isLoading) {
    return (
      <div
        role="status"
        className="flex h-56 shrink-0 items-center justify-center rounded-field border border-base-300 bg-base-100"
      >
        <span className="loading loading-spinner loading-sm" aria-hidden="true" />
        <span className="sr-only">Loading task result details</span>
      </div>
    );
  }

  return (
    <p
      role="alert"
      className="rounded-field border border-error/30 bg-error/10 px-3 py-2 text-xs text-base-content"
    >
      Task result details could not be loaded.
    </p>
  );
}
