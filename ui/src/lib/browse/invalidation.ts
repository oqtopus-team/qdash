import type { InvalidateQueryFilters, Query, QueryClient } from "@tanstack/react-query";

import {
  getGetExecutionGraphQueryKey,
  getGetExecutionQueryKey,
  getListExecutionGroupsQueryKey,
  getListExecutionsQueryKey,
} from "@/client/execution/execution";
import { getListTaskResultsQueryKey } from "@/client/task-result/task-result";
import { getGetTaskResultQueryKey } from "@/client/task/task";
import { getAccessToken } from "@/lib/auth/session";
import { resultScopeKey } from "@/lib/browse/figureRenditionCache";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { isBrowseScopedQueryKey, projectIdFromBrowseKey } from "@/lib/browse/scope";

const belongsTo =
  (projectId: string) =>
  ({ queryKey }: Query): boolean =>
    projectIdFromBrowseKey(queryKey) === projectId;

/** Marks everything browsed in one project stale and reloads what is on screen. */
export function invalidateBrowseProject(
  queryClient: QueryClient,
  projectId: string,
): Promise<void> {
  return queryClient.invalidateQueries({ predicate: belongsTo(projectId) });
}

/**
 * Marks one project's queries of an API path and the paths below it stale: `/task-results` also
 * covers `/task-results/{id}`, but not `/task-results-archive`.
 */
export function invalidateBrowseResource(
  queryClient: QueryClient,
  projectId: string,
  resourcePrefix: string,
  options?: Pick<InvalidateQueryFilters, "refetchType">,
): Promise<void> {
  const inProject = belongsTo(projectId);
  return queryClient.invalidateQueries({
    ...options,
    predicate: (query) => {
      const path = query.queryKey[2];
      return (
        inProject(query) &&
        typeof path === "string" &&
        (path === resourcePrefix || path.startsWith(`${resourcePrefix}/`))
      );
    },
  });
}

/**
 * Marks the queries of exact API paths stale after a change made in `projectId`: the project's
 * browse-scoped ones and, as their keys do not say whose they are, every generated one.
 */
function invalidatePaths(
  queryClient: QueryClient,
  projectId: string | null,
  paths: readonly string[],
): Promise<void> {
  return queryClient.invalidateQueries({
    predicate: ({ queryKey }) => {
      const isScoped = isBrowseScopedQueryKey(queryKey);
      if (isScoped && projectIdFromBrowseKey(queryKey) !== projectId) return false;
      const path = queryKey[isScoped ? 2 : 0];
      return typeof path === "string" && paths.includes(path);
    },
  });
}

/**
 * Reloads the execution lists, and one execution's detail and graph, after a change to it. `projectId` is
 * the project the change was requested in, not the one open when the answer arrives.
 */
export function invalidateExecutions(
  queryClient: QueryClient,
  projectId: string | null,
  executionId?: string | null,
): Promise<void> {
  return invalidatePaths(queryClient, projectId, [
    getListExecutionsQueryKey()[0],
    getListExecutionGroupsQueryKey()[0],
    ...(executionId
      ? [getGetExecutionQueryKey(executionId)[0], getGetExecutionGraphQueryKey(executionId)[0]]
      : []),
  ]);
}

/** Like `invalidateExecutions`, for the task-result lists and one result's detail. */
export function invalidateTaskResults(
  queryClient: QueryClient,
  projectId: string | null,
  taskId?: string | null,
): Promise<void> {
  return invalidatePaths(queryClient, projectId, [
    getListTaskResultsQueryKey()[0],
    ...(taskId ? [getGetTaskResultQueryKey(taskId)[0]] : []),
  ]);
}

/**
 * Removes queries and aborts their requests. Removing a query alone leaves its data with the
 * components that show it, so each is reset first; one still mounted then asks again under the
 * project and session it has by its next render.
 */
function dropQueries(queryClient: QueryClient, predicate: (query: Query) => boolean): void {
  const cache = queryClient.getQueryCache();
  for (const query of cache.findAll({ predicate })) {
    query.reset();
    cache.remove(query);
  }
}

/** Forgets everything browsed in a project the user can no longer open. */
export function disposeBrowseProject(queryClient: QueryClient, projectId: string): void {
  dropQueries(queryClient, belongsTo(projectId));
  if (figurePreviewCache.scope?.projectId === projectId) figurePreviewCache.setScope(null);
}

/**
 * Forgets everything browsed in a project outside `allowedProjectIds`, the user's memberships.
 * It looks at what is cached rather than at the previous memberships, so it also reaches a
 * project browsed, or prefetched from the saved choice, before the first list arrived.
 */
export function disposeBrowseProjectsNotIn(
  queryClient: QueryClient,
  allowedProjectIds: ReadonlySet<string>,
): void {
  const cached = queryClient
    .getQueryCache()
    .getAll()
    .map(({ queryKey }) => projectIdFromBrowseKey(queryKey));
  for (const projectId of new Set([...cached, figurePreviewCache.scope?.projectId])) {
    if (projectId && !allowedProjectIds.has(projectId)) {
      disposeBrowseProject(queryClient, projectId);
    }
  }
}

/** Forgets everything browsed in any project, as on sign-out or when another user signs in. */
export function disposeAllBrowseCaches(queryClient: QueryClient): void {
  dropQueries(queryClient, ({ queryKey }) => isBrowseScopedQueryKey(queryKey));
  const { scope } = figurePreviewCache;
  // A mounted view may have moved the figures to the new session already; those hold nothing of
  // the previous one, and clearing them would leave the view waiting for figures nobody loads.
  if (scope && scope.key !== resultScopeKey(scope.projectId, getAccessToken())) {
    figurePreviewCache.setScope(null);
  }
}
