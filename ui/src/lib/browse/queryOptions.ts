import type { AxiosRequestConfig } from "axios";

import {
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
import { isExecutionTerminal } from "@/lib/executionStatus";
import type { ListExecutionsParams, ListTaskResultsParams } from "@/schemas";

/*
 * Query options of the project-scoped browsing layer. A route prefetch and the hook that reads
 * its answer both build them here, so they share one key, one pinned request and one stale time.
 */

interface BrowseQueryOptions {
  /** Further request options, such as a timeout; the project header stays pinned. */
  request?: AxiosRequestConfig;
}

/** A record that has ended rarely changes; one in progress, or not loaded yet, may at any time. */
function recordStaleTime(status: string | null | undefined): number {
  return browseStaleTime(isExecutionTerminal(status) ? "historical" : "active");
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
      staleTime: (query) => recordStaleTime(query.state.data?.data.status),
    },
    request: pinnedProjectRequest(projectId, options?.request),
  });
}

export function scopedExecutionDetailQueryOptions(
  projectId: string,
  executionId: string,
  options?: BrowseQueryOptions,
) {
  return getGetExecutionQueryOptions(executionId, {
    query: {
      queryKey: scopedQueryKey(projectId, getGetExecutionQueryKey(executionId)),
      staleTime: (query) => recordStaleTime(query.state.data?.data.status),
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
