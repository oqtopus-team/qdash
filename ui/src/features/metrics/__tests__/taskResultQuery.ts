import type { TaskResultResponse } from "@/schemas";

/** A completed result for `qid` with one figure, a warning, and every parameter group. */
export function taskResultFor(taskId: string, qid: string): TaskResultResponse {
  return {
    task_id: taskId,
    task_name: "CheckT1",
    qid,
    status: "completed",
    execution_id: "exec-1",
    message: `Fitted T1 for ${qid}`,
    elapsed_time: "0:01:05",
    end_at: "2026-12-01T00:00:00+00:00",
    figure_path: [`/figures/${qid}.png`],
    json_figure_path: [],
    raw_data_path: [`/raw/${qid}.nc`],
    warnings: [{ code: "short_window", message: `Sweep window short for ${qid}` }],
    output_parameters: { t1: { value: 25.1, error: 0.5, unit: "us" } },
    input_parameters: { qubit_frequency: { value: 7.12, unit: "GHz" } },
    run_parameters: { shots: { value: 1024 } },
  };
}

interface TaskResultQueryOptions {
  query?: { enabled?: boolean };
}

/**
 * A stand-in for `useGetTaskResult` that serves `results` by task ID. A disabled query returns
 * nothing, as TanStack Query does, and an unknown ID fails like a 404.
 */
export function fakeTaskResultQuery(results: Record<string, TaskResultResponse>) {
  return (taskId: string, options?: TaskResultQueryOptions) => {
    if (options?.query?.enabled === false) {
      return { data: undefined, isLoading: false, isError: false };
    }
    const result = results[taskId];
    return result
      ? { data: { data: result }, isLoading: false, isError: false }
      : { data: undefined, isLoading: false, isError: true };
  };
}

export const loadingTaskResultQuery = () => ({ data: undefined, isLoading: true, isError: false });
