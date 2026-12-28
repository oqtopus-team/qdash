import type { Task, TaskResultSummary } from "@/schemas";

/** Fields only a full task result carries; a summary row has to load them by task ID. */
type TaskDetailFields = Pick<
  Task,
  | "figure_path"
  | "json_figure_path"
  | "raw_data_path"
  | "input_parameters"
  | "output_parameters"
  | "run_parameters"
>;

/**
 * One qubit's or coupling's result on the chip page. The latest results are read as
 * `TaskResultSummary`, which counts its figures but omits their paths and the parameters, and the
 * results of a date as full tasks, which carry both. Either is a row as it is.
 */
export interface ChipTaskRow extends TaskResultSummary, TaskDetailFields {}

/** Task results of a chip view, keyed by qubit or coupling ID. */
export type ChipTaskRows = Readonly<Record<string, ChipTaskRow>>;

/** Whether a row is a summary, whose paths and parameters are unknown rather than absent. */
function isSummaryRow(row: ChipTaskRow): boolean {
  return row.figure_count !== undefined;
}

/**
 * The task ID to load a row's paths and parameters by, or null when the row already carries them
 * or stands for a target without a result.
 */
export function detailTaskId(row: ChipTaskRow | null | undefined): string | null {
  return row && isSummaryRow(row) ? row.task_id || null : null;
}

/** The number of figures a row has, whichever way it was read. */
export function rowFigureCount(row: Pick<ChipTaskRow, "figure_count" | "figure_path">): number {
  return row.figure_count ?? row.figure_path?.length ?? 0;
}

/**
 * Changes when a task may have written its files again, such as when it ends, so nothing loaded
 * for an earlier state of a result is shown for its current one.
 */
export function rowVersion(row: ChipTaskRow): string {
  return `${row.task_id ?? ""}:${row.figure_count ?? ""}:${row.status ?? ""}:${row.end_at ?? ""}`;
}
