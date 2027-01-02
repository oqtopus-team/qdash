import { type UseQueryOptions, type UseQueryResult, useQueries } from "@tanstack/react-query";

import {
  type getExecution,
  type getExecutionGraph,
  useGetExecution,
  useGetExecutionGraph,
} from "@/client/execution/execution";
import {
  getListTaskResultsQueryOptions,
  type listTaskResults,
  useListTaskResults,
} from "@/client/task-result/task-result";
import { type getTaskResult, useGetTaskResult } from "@/client/task/task";
import { useProjectOptional } from "@/contexts/ProjectContext";
import { getProjectId } from "@/lib/auth/session";
import {
  scopedExecutionDetailQueryOptions,
  scopedExecutionGraphQueryOptions,
  scopedTaskResultDetailQueryOptions,
  scopedTaskResultsListQueryOptions,
} from "@/lib/browse/queryOptions";
import type {
  Detail,
  GetExecutionGraphParams,
  GetExecutionParams,
  HTTPValidationError,
  ListTaskResultsParams,
  TaskResultListItem,
} from "@/schemas";

type RecordQueryOptions<TData, TError = HTTPValidationError> = Pick<
  UseQueryOptions<TData, TError>,
  "enabled" | "refetchInterval" | "retry"
>;

interface BrowseProject {
  /** The project to browse; null while it is not known, or when there is none. */
  projectId: string | null;
  /** The app has not settled on a project yet: ask for nothing and show the loading state. */
  isPending: boolean;
}

/**
 * The project browsed now, from `ProjectProvider`. A view rendered without the provider, as in a
 * unit test, uses the saved project, or requests of no particular project when none is saved.
 */
export function useBrowseProject(): BrowseProject {
  const context = useProjectOptional();
  if (!context) return { projectId: getProjectId(), isPending: false };
  return { projectId: context.browseProjectId, isPending: context.browseProjectId === null };
}

/**
 * What a view may show of an answer. While the project is pending the query has a key of no
 * project, under which another project's data may be cached, so none of it is passed on.
 */
function settledAnswer<TData>(
  answer: { data: TData | undefined; isLoading: boolean; isError: boolean },
  isPending: boolean,
) {
  return isPending ? { data: undefined, isLoading: true, isError: false } : answer;
}

/** One task result, cached per project and shared by every view that shows it. */
export function useBrowseTaskResult(
  taskId: string,
  options?: RecordQueryOptions<Awaited<ReturnType<typeof getTaskResult>>>,
) {
  const { projectId, isPending } = useBrowseProject();
  const { data, isLoading, isError } = useGetTaskResult(taskId, {
    query: {
      ...(projectId && scopedTaskResultDetailQueryOptions(projectId, taskId)),
      ...options,
      ...(isPending && { enabled: false }),
    },
  });
  return settledAnswer({ data, isLoading, isError }, isPending);
}

/**
 * One execution, cached per project and shared by every view that shows it. Pass
 * `include_tasks: false` unless the view needs the full result of every task.
 */
export function useBrowseExecution(
  executionId: string,
  params?: GetExecutionParams,
  options?: RecordQueryOptions<Awaited<ReturnType<typeof getExecution>>>,
) {
  const { projectId, isPending } = useBrowseProject();
  const { data, isLoading, isError } = useGetExecution(executionId, params, {
    query: {
      ...(projectId && scopedExecutionDetailQueryOptions(projectId, executionId, params)),
      ...options,
      ...(isPending && { enabled: false }),
    },
  });
  return settledAnswer({ data, isLoading, isError }, isPending);
}

/** An execution's tasks aggregated by planned call, cached per project. */
export function useBrowseExecutionGraph(
  executionId: string,
  params?: GetExecutionGraphParams,
  options?: RecordQueryOptions<
    Awaited<ReturnType<typeof getExecutionGraph>>,
    Detail | HTTPValidationError
  >,
) {
  const { projectId, isPending } = useBrowseProject();
  const { data, isLoading, isError, refetch } = useGetExecutionGraph(executionId, params, {
    query: {
      ...(projectId && scopedExecutionGraphQueryOptions(projectId, executionId, params)),
      ...options,
      ...(isPending && { enabled: false }),
    },
  });
  return { ...settledAnswer({ data, isLoading, isError }, isPending), refetch };
}

type TaskResultList = Awaited<ReturnType<typeof listTaskResults>>;
type TaskResultListOptions = Pick<
  UseQueryOptions<TaskResultList, Detail | HTTPValidationError>,
  "enabled" | "refetchInterval" | "placeholderData"
>;

/** One page of a task result list, cached per project. */
export function useBrowseTaskResultList(
  params: ListTaskResultsParams,
  options?: TaskResultListOptions,
) {
  const { projectId, isPending } = useBrowseProject();
  const { data, isLoading, isError, isPlaceholderData, refetch } = useListTaskResults(params, {
    query: {
      ...(projectId && scopedTaskResultsListQueryOptions(projectId, params)),
      ...options,
      ...(isPending && { enabled: false }),
    },
  });
  return { ...settledAnswer({ data, isLoading, isError }, isPending), isPlaceholderData, refetch };
}

/**
 * The items of every answered list, once per task: a task that starts between two requests can
 * move from one page to the next.
 */
function combineTaskResultLists(results: UseQueryResult<TaskResultList, unknown>[]) {
  const items = new Map<string, TaskResultListItem>();
  for (const { data } of results) {
    for (const item of data?.data.items ?? []) items.set(item.task_id, item);
  }
  return {
    items: [...items.values()],
    /** What each list says its total is, or null while it has no answer. */
    totals: results.map(({ data }) => data?.data.total ?? null),
    isLoading: results.some((result) => result.isLoading),
    isError: results.some((result) => result.isError),
  };
}

const PENDING_ITEMS: ReturnType<typeof combineTaskResultLists> = {
  items: [],
  totals: [],
  isLoading: true,
  isError: false,
};

/**
 * The items of several task result lists, such as the pages of one, in the order of `lists`. A
 * disabled read keeps the items it has.
 */
export function useBrowseTaskResultItems(
  lists: readonly ListTaskResultsParams[],
  {
    enabled = true,
    refetchInterval,
  }: { enabled?: boolean } & Pick<TaskResultListOptions, "refetchInterval"> = {},
) {
  const { projectId, isPending } = useBrowseProject();
  const combined = useQueries({
    queries: lists.map((params) => ({
      ...(projectId
        ? scopedTaskResultsListQueryOptions(projectId, params)
        : getListTaskResultsQueryOptions(params)),
      refetchInterval,
      enabled: !isPending && enabled,
    })),
    combine: combineTaskResultLists,
  });
  return isPending ? PENDING_ITEMS : combined;
}
