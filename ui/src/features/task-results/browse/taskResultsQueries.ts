import { infiniteQueryOptions, queryOptions, skipToken } from "@tanstack/react-query";

import { listTaskResults } from "@/client/task-result/task-result";
import type { LoadedPage, ResultSnapshot } from "@/features/task-results/browse/loadedResults";
import type { TaskResultsCriteria } from "@/features/task-results/browse/taskResultsFilter";
import type { ResultScope } from "@/lib/browse/figureRenditionCache";
import { pinnedProjectRequest, scopedQueryKey } from "@/lib/browse/scope";
import type { ListTaskResultsParams } from "@/schemas";

/**
 * Results the browser loads in the background and filters itself. A larger project is filtered
 * and sorted by the server, whose pages have no such limit.
 */
export const INDEX_MAX_ROWS = 5_000;
/**
 * The size up to which an index that is already loaded is kept. The room above `INDEX_MAX_ROWS`
 * lets a project grow past that limit without its list falling back to the server's first page.
 */
export const INDEX_KEEP_ROWS = 2 * INDEX_MAX_ROWS;
const FIRST_PAGE_SIZE = 50;
export const INDEX_CHUNK_SIZE = 500;
export const HEAD_SIZE = 20;
const POLL_INTERVAL_MS = 20_000;
/** The most the API returns at once; more results than that rarely run at the same time. */
const RUNNING_LIMIT = 500;

/** The filters the list API knows; include and exclude are applied in the browser. */
export type ServerFilters = Omit<
  ListTaskResultsParams,
  "skip" | "limit" | "include_counts" | "sort_order" | "cursor"
>;

/** What names one server list; the API's default order is left out. */
export type ServerListParams = ServerFilters & Pick<ListTaskResultsParams, "sort_order">;

interface PageParam {
  /** Results the pages before this one asked for. */
  skip: number;
  limit: number;
  /** Where the page before this one ended; without it, the page starts at `skip`. */
  cursor?: string;
}

/**
 * The head of the scope's query keys, below the project's "/task-results" so that invalidating
 * that resource refreshes these too. The scope's own key also tells sessions apart.
 */
export function scopeRoot({ key, projectId }: ResultScope): readonly unknown[] {
  const root = ["/task-results", "browse", key] as const;
  return projectId ? scopedQueryKey(projectId, root) : root;
}

export function serverFilters(criteria: TaskResultsCriteria): ServerFilters {
  return {
    status: criteria.status === "all" ? undefined : criteria.status,
    chip_id: criteria.chipId.trim() || undefined,
    task_name: criteria.taskName.trim() || undefined,
    qid: criteria.qid.trim() || undefined,
    execution_id: criteria.executionId.trim() || undefined,
    username: criteria.username.trim() || undefined,
    start_from: criteria.startFrom || undefined,
    start_to: criteria.startTo || undefined,
    message_contains: criteria.message.trim() || undefined,
  };
}

/**
 * The page after `lastPage`. The API seeks to a cursor directly but walks past every skipped
 * result, so `skip` is left to a page that names no cursor.
 */
function pageAfter(lastPage: LoadedPage, { skip, limit }: PageParam): PageParam {
  const cursor = lastPage.next_cursor ?? undefined;
  return { skip: skip + limit, limit: INDEX_CHUNK_SIZE, cursor };
}

function pageRequest({ skip, limit, cursor }: PageParam): ListTaskResultsParams {
  const start = cursor ? { cursor } : { skip };
  return { ...start, limit, include_counts: false };
}

async function fetchPage(
  { projectId }: ResultScope,
  params: ListTaskResultsParams,
  signal: AbortSignal,
): Promise<LoadedPage> {
  const requestedAt = Date.now();
  const request = projectId ? pinnedProjectRequest(projectId) : undefined;
  const response = await listTaskResults(params, request, signal);
  return { ...response.data, requestedAt };
}

// The view merges or offers new results and refreshes when needed, so no query reloads the list.
const NO_AUTO_REFRESH = {
  staleTime: Number.POSITIVE_INFINITY,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
} as const;

/**
 * Results filtered and sorted by the server: a small first page with the counts, then larger
 * ones on demand to the end of the list.
 */
export function serverResultsQuery(scope: ResultScope, listParams: ServerListParams) {
  return infiniteQueryOptions({
    queryKey: [...scopeRoot(scope), "server", listParams],
    queryFn: ({ pageParam, signal }) =>
      fetchPage(
        scope,
        { ...listParams, ...pageRequest(pageParam), include_counts: pageParam.skip === 0 },
        signal,
      ),
    initialPageParam: { skip: 0, limit: FIRST_PAGE_SIZE } as PageParam,
    getNextPageParam: (lastPage, pages, pageParam): PageParam | undefined => {
      const { skip, limit } = pageParam;
      if (lastPage.items.length < limit) return undefined;
      // Results recorded since the first page push others past the total it counted, so a list
      // of several pages ends at a short one.
      const ended = skip === 0 && limit >= pages[0].total;
      return ended ? undefined : pageAfter(lastPage, pageParam);
    },
    ...NO_AUTO_REFRESH,
  });
}

/** Every result of the scope in chunks, up to the size the browser keeps. */
export function indexQuery(scope: ResultScope) {
  return infiniteQueryOptions({
    queryKey: [...scopeRoot(scope), "index"],
    queryFn: ({ pageParam, signal }) => fetchPage(scope, pageRequest(pageParam), signal),
    initialPageParam: { skip: 0, limit: INDEX_CHUNK_SIZE } as PageParam,
    // The number of results may change while the index loads, so it ends at the first short
    // chunk, not at the total counted when it began.
    getNextPageParam: (lastPage, _pages, pageParam): PageParam | undefined =>
      lastPage.items.length === INDEX_CHUNK_SIZE &&
      pageParam.skip + INDEX_CHUNK_SIZE < INDEX_KEEP_ROWS
        ? pageAfter(lastPage, pageParam)
        : undefined,
    ...NO_AUTO_REFRESH,
  });
}

// Asked for regularly while the tab is visible.
const POLLED = {
  staleTime: POLL_INTERVAL_MS,
  refetchInterval: POLL_INTERVAL_MS,
  refetchIntervalInBackground: false,
} as const;

/** The newest results that match `filters`. */
export function headQuery(scope: ResultScope, filters: ServerFilters) {
  return queryOptions({
    queryKey: [...scopeRoot(scope), "head", filters],
    queryFn: ({ signal }) =>
      fetchPage(scope, { ...filters, skip: 0, limit: HEAD_SIZE, include_counts: false }, signal),
    ...POLLED,
  });
}

/** The project's running results, which tell when one older than the newest results has ended. */
export function runningQuery(scope: ResultScope) {
  return queryOptions({
    queryKey: [...scopeRoot(scope), "running"],
    queryFn: ({ signal }) =>
      fetchPage(
        scope,
        { status: "running", skip: 0, limit: RUNNING_LIMIT, include_counts: false },
        signal,
      ),
    ...POLLED,
  });
}

/**
 * The list polled results are merged into: the browser's own, or one from the server. "project"
 * holds the results its total does not count yet, whichever list they were seen in.
 */
export type LiveList = "local" | "project" | ServerListParams;

/**
 * The polled results merged into a list since it was loaded. They are written to the cache, not
 * requested, so they live as long as the list beside them and never reach another scope.
 */
export function liveResultsQuery(scope: ResultScope, list: LiveList) {
  return queryOptions<{ snapshots: ResultSnapshot[]; mergedAt: number }>({
    queryKey: [...scopeRoot(scope), "live", list],
    queryFn: skipToken,
    staleTime: Number.POSITIVE_INFINITY,
  });
}

/** The answer `headQuery` would get, read from a first page of the newest results. */
export function headOf(firstPage: LoadedPage): LoadedPage {
  return { ...firstPage, items: firstPage.items.slice(0, HEAD_SIZE) };
}
