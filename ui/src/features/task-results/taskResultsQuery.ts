import { getListTaskResultsQueryOptions } from "@/client/task-result/task-result";
import { readTaskResultsViewMode } from "@/features/task-results/taskResultsViewMode";
import { prefetchDefaultBackendTasks, type PagePrefetchRequest } from "@/lib/router/prefetch";
import type { ListTaskResultsParams } from "@/schemas";

export const TASK_RESULTS_PAGE_SIZE = 50;
/** Results move as executions run; a revisit within this time reuses the list on screen. */
export const TASK_RESULTS_STALE_TIME_MS = 15_000;

export type TaskResultFilters = {
  status: string;
  chipId: string;
  taskName: string;
  qid: string;
  executionId: string;
  username: string;
  message: string;
};

export type SearchParamReader = {
  get(name: string): string | null;
  toString(): string;
};

/** The filters the Task results URL holds; an absent filter is empty, and the status is "all". */
export function readTaskResultFilters(searchParams: SearchParamReader): TaskResultFilters {
  return {
    status: searchParams.get("status") || "all",
    chipId: searchParams.get("chip_id") || "",
    taskName: searchParams.get("task_name") || "",
    qid: searchParams.get("qid") || "",
    executionId: searchParams.get("execution_id") || "",
    username: searchParams.get("username") || "",
    message: searchParams.get("message_contains") || "",
  };
}

/** The number of results the URL's page skips. */
export function readTaskResultsSkip(searchParams: SearchParamReader): number {
  return Number(searchParams.get("skip") || 0);
}

/** The list request for one set of filters and page; an empty filter is left out. */
export function taskResultsListParams(
  filters: TaskResultFilters,
  skip: number,
): ListTaskResultsParams {
  return {
    status: filters.status === "all" ? undefined : filters.status,
    chip_id: filters.chipId || undefined,
    task_name: filters.taskName || undefined,
    qid: filters.qid || undefined,
    execution_id: filters.executionId || undefined,
    username: filters.username || undefined,
    message_contains: filters.message || undefined,
    skip,
    limit: TASK_RESULTS_PAGE_SIZE,
  };
}

/**
 * The first queries of the Task results page: the task catalog and, for the Classic view, the
 * list the URL selects. The compact view queries its own list, and rewrites the URL while the
 * user types, so prefetching the Classic list there would only add unused requests.
 */
export function prefetchTaskResultsPage({
  queryClient,
  searchParams,
}: PagePrefetchRequest): Promise<unknown> {
  if (readTaskResultsViewMode(searchParams) === "compact") {
    return prefetchDefaultBackendTasks(queryClient);
  }
  const params = taskResultsListParams(
    readTaskResultFilters(searchParams),
    readTaskResultsSkip(searchParams),
  );
  return Promise.all([
    prefetchDefaultBackendTasks(queryClient),
    queryClient.prefetchQuery(
      getListTaskResultsQueryOptions(params, { query: { staleTime: TASK_RESULTS_STALE_TIME_MS } }),
    ),
  ]);
}
