import type { UseQueryOptions } from "@tanstack/react-query";

import { type getExecution, useGetExecution } from "@/client/execution/execution";
import { type getTaskResult, useGetTaskResult } from "@/client/task/task";
import { useProjectOptional } from "@/contexts/ProjectContext";
import { getProjectId } from "@/lib/auth/session";
import {
  scopedExecutionDetailQueryOptions,
  scopedTaskResultDetailQueryOptions,
} from "@/lib/browse/queryOptions";
import type { HTTPValidationError } from "@/schemas";

type RecordQueryOptions<TData> = Pick<
  UseQueryOptions<TData, HTTPValidationError>,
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

/** One execution, cached per project and shared by every view that shows it. */
export function useBrowseExecution(
  executionId: string,
  options?: RecordQueryOptions<Awaited<ReturnType<typeof getExecution>>>,
) {
  const { projectId, isPending } = useBrowseProject();
  const { data, isLoading, isError } = useGetExecution(executionId, {
    query: {
      ...(projectId && scopedExecutionDetailQueryOptions(projectId, executionId)),
      ...options,
      ...(isPending && { enabled: false }),
    },
  });
  return settledAnswer({ data, isLoading, isError }, isPending);
}
