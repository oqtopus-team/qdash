import type { QueryClient } from "@tanstack/react-query";

import {
  getGetTaskFileSettingsQueryOptions,
  getListTaskInfoQueryOptions,
} from "@/client/task-file/task-file";
import { getAccessToken, getProjectId } from "@/lib/auth/session";
import { stringifySearch } from "@/lib/router/search";

/** What a page prefetch depends on besides path params: the page's query string. */
export interface PrefetchDeps {
  searchStr: string;
}

/** What a page prefetch reads: the cache to fill, the requests' project, and the query string. */
export interface PagePrefetchRequest {
  queryClient: QueryClient;
  /** The project every request of this prefetch carries in its `X-Project-Id` header. */
  projectId: string;
  /** The page's query string, read with `get` as the page reads it. */
  searchParams: URLSearchParams;
}

/**
 * Fills the query cache for one page. It should start each request with the same query options
 * (key, function, stale time) as the hook on the page, so the page reads the cached answer.
 */
export type PagePrefetch = (request: PagePrefetchRequest) => Promise<unknown>;

/**
 * `loaderDeps` of a prefetching route: the query string, so a preload of another filter or
 * project starts its own prefetch instead of reusing the router's cached preload.
 */
export function prefetchLoaderDeps({ search }: { search: Record<string, unknown> }): PrefetchDeps {
  return { searchStr: stringifySearch(search) };
}

/**
 * `loaderDeps` that key the loader by `project` and the named search params only, the ones its
 * prefetch reads. A change to any other param, such as a chart option, keeps the router's match
 * and does not run the prefetch again.
 */
export function prefetchLoaderDepsOn(
  ...keys: string[]
): (options: { search: Record<string, unknown> }) => PrefetchDeps {
  const picked = ["project", ...keys];
  return ({ search }) =>
    prefetchLoaderDeps({
      search: Object.fromEntries(picked.filter((key) => key in search).map((k) => [k, search[k]])),
    });
}

/**
 * The project a page may prefetch for, or null when it must not prefetch.
 *
 * Requests carry the stored project, and generated query keys do not include it. Without a
 * session or a stored project the request would fail or answer for no project. When the URL
 * names another project (a deep link, or Back to another project's entry), `ProjectProvider`
 * switches to it and resets the cache, so data fetched for the stored one would be thrown away.
 */
export function prefetchProjectId(searchParams: URLSearchParams): string | null {
  if (!getAccessToken()) return null;
  const projectId = getProjectId();
  if (!projectId) return null;
  const urlProjectId = searchParams.get("project");
  if (urlProjectId && urlProjectId !== projectId) return null;
  return projectId;
}

/**
 * Starts a page's prefetch from its route loader without holding up the navigation.
 *
 * The loader returns at once: the requests run while the page's code loads (or, for a hover
 * preload, before the click), and the page's own queries pick up the cached or in-flight answer
 * instead of starting their own. A failed request stays in the query cache, where the page's
 * query retries it and shows its usual error state; nothing here rejects or throws.
 */
export function startPagePrefetch(
  queryClient: QueryClient,
  deps: PrefetchDeps,
  prefetch: PagePrefetch,
): void {
  const searchParams = new URLSearchParams(deps.searchStr);
  const projectId = prefetchProjectId(searchParams);
  if (!projectId) return;
  try {
    prefetch({ queryClient, projectId, searchParams }).catch(ignorePrefetchFailure);
  } catch (error) {
    ignorePrefetchFailure(error);
  }
}

function ignorePrefetchFailure(_error: unknown): void {
  // The page's own query reports the failure when it runs; a prefetch has no UI of its own.
}

/**
 * The task-file settings, then the task list of their default backend, as task pickers read them.
 * Without a configured default backend there is no task list to warm.
 */
export async function prefetchDefaultBackendTasks(queryClient: QueryClient): Promise<void> {
  const settings = await queryClient.fetchQuery(getGetTaskFileSettingsQueryOptions());
  const backend = settings.data.default_backend;
  if (!backend) return;
  await queryClient.prefetchQuery(getListTaskInfoQueryOptions({ backend }));
}
