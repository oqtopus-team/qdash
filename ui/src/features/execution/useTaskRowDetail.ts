import { useMemo } from "react";

import type { TaskResultResponse } from "@/schemas";

import { useBrowseTaskResult } from "@/hooks/useBrowseQueries";
import { taskResultPollInterval } from "@/lib/executionPolling";
import { type ChipTaskRow, detailTaskId } from "@/lib/utils/chipTaskRow";

/** What a summary row leaves to the full result. */
type TaskRowDetail = Pick<
  TaskResultResponse,
  | "note"
  | "figure_path"
  | "json_figure_path"
  | "raw_data_path"
  | "input_parameters"
  | "output_parameters"
  | "run_parameters"
>;

/**
 * The files, parameters and note a task row leaves out. They are requested only for a summary
 * row, and again while its task runs. The row keeps its own status, message and warnings, as its
 * list may have been read later.
 */
export function useTaskRowDetail(row: ChipTaskRow | null) {
  const taskId = detailTaskId(row);
  const { data, isLoading, isError } = useBrowseTaskResult(taskId ?? "", {
    enabled: taskId !== null,
    refetchInterval: (query) => taskResultPollInterval(query.state.data?.data.status),
  });
  const result = taskId === null ? undefined : data?.data;
  const detail = useMemo(
    (): Partial<TaskRowDetail> =>
      result
        ? {
            note: result.note,
            figure_path: result.figure_path,
            json_figure_path: result.json_figure_path,
            raw_data_path: result.raw_data_path,
            input_parameters: result.input_parameters,
            output_parameters: result.output_parameters,
            run_parameters: result.run_parameters,
          }
        : {},
    [result],
  );
  return {
    detail,
    isLoading: taskId !== null && isLoading,
    isError: taskId !== null && isError && !result,
  };
}
