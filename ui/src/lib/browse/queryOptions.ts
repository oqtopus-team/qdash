import type { AxiosRequestConfig } from "axios";

import {
  getGetExecutionGraphQueryKey,
  getGetExecutionGraphQueryOptions,
  getGetExecutionQueryKey,
  getGetExecutionQueryOptions,
  getListExecutionsQueryKey,
  getListExecutionsQueryOptions,
} from "@/client/execution/execution";
import {
  getListTaskResultsQueryKey,
  getListTaskResultsQueryOptions,
} from "@/client/task-result/task-result";
import { getGetTaskResultQueryKey, getGetTaskResultQueryOptions } from "@/client/task/task";
import { browseStaleTime } from "@/lib/browse/freshness";
import { pinnedProjectRequest, scopedQueryKey } from "@/lib/browse/scope";
import { isExecutionTerminal, isTaskResultTerminal } from "@/lib/executionStatus";
import type {
  GetExecutionGraphParams,
  GetExecutionParams,
  ListExecutionsParams,
  ListTaskResultsParams,
} from "@/schemas";

/*
 * Query options of the project-scoped browsing layer. A route prefetch and the hook that reads
 * its answer both build them here, so they share one key, one pinned request and one stale time.
 */

interface BrowseQueryOptions {
  /** Further request options, such as a timeout; the project header stays pinned. */
  request?: AxiosRequestConfig;
}

/** A record that has ended rarely changes; one in progress, or not loaded yet, may at any time. */
function recordStaleTime(hasEnded: boolean): number {
  return browseStaleTime(hasEnded ? "historical" : "active");
}

export function scopedTaskResultsListQueryOptions(
  projectId: string,
  params: ListTaskResultsParams,
  options?: BrowseQueryOptions,
) {
  return getListTaskResultsQueryOptions(params, {
    query: {
      queryKey: scopedQueryKey(projectId, getListTaskResultsQueryKey(params)),
      staleTime: browseStaleTime("list"),
    },
    request: pinnedProjectRequest(projectId, options?.request),
  });
}

export function scopedTaskResultDetailQueryOptions(
  projectId: string,
  taskId: string,
  options?: BrowseQueryOptions,
) {
  return getGetTaskResultQueryOptions(taskId, {
    query: {
      queryKey: scopedQueryKey(projectId, getGetTaskResultQueryKey(taskId)),
      staleTime: (query) => recordStaleTime(isTaskResultTerminal(query.state.data?.data.status)),
    },
    request: pinnedProjectRequest(projectId, options?.request),
  });
}

export function scopedExecutionDetailQueryOptions(
  projectId: string,
  executionId: string,
  params?: GetExecutionParams,
  options?: BrowseQueryOptions,
) {
  return getGetExecutionQueryOptions(executionId, params, {
    query: {
      queryKey: scopedQueryKey(projectId, getGetExecutionQueryKey(executionId, params)),
      staleTime: (query) => recordStaleTime(isExecutionTerminal(query.state.data?.data.status)),
    },
    request: pinnedProjectRequest(projectId, options?.request),
  });
}

export function scopedExecutionGraphQueryOptions(
  projectId: string,
  executionId: string,
  params?: GetExecutionGraphParams,
  options?: BrowseQueryOptions,
) {
  return getGetExecutionGraphQueryOptions(executionId, params, {
    query: {
      queryKey: scopedQueryKey(projectId, getGetExecutionGraphQueryKey(executionId, params)),
      // The graph does not say whether its execution has ended, so it may always change.
      staleTime: browseStaleTime("active"),
    },
    request: pinnedProjectRequest(projectId, options?.request),
  });
}

export function scopedExecutionsListQueryOptions(
  projectId: string,
  params: ListExecutionsParams,
  options?: BrowseQueryOptions,
) {
  return getListExecutionsQueryOptions(params, {
    query: {
      queryKey: scopedQueryKey(projectId, getListExecutionsQueryKey(params)),
      staleTime: browseStaleTime("list"),
    },
    request: pinnedProjectRequest(projectId, options?.request),
  });
}
