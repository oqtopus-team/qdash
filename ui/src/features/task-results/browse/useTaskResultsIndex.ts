import { useDebouncedValue } from "@tanstack/react-pacer";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState } from "react";

import { getListTaskResultsQueryKey } from "@/client/task-result/task-result";
import {
  changedRunningResults,
  countPendingUpdates,
  type LoadedPage,
  type LoadedResults,
  mergeFreshest,
  type PendingUpdates,
  runningResults,
} from "@/features/task-results/browse/loadedResults";
import {
  filterTaskResultsWithCounts,
  parseTime,
  type TaskResultsCriteria,
} from "@/features/task-results/browse/taskResultsFilter";
import {
  INDEX_CHUNK_SIZE,
  INDEX_KEEP_ROWS,
  INDEX_MAX_ROWS,
  headOf,
  headQuery,
  indexQuery,
  runningQuery,
  scopeRoot,
  type ServerFilters,
  serverFilters,
  type ServerListParams,
  serverResultsQuery,
} from "@/features/task-results/browse/taskResultsQueries";
import type { ResultScope } from "@/lib/browse/figureRenditionCache";
import { invalidateBrowseResource } from "@/lib/browse/invalidation";
import type { TaskResultListItem } from "@/schemas";

const SERVER_QUERY_DEBOUNCE_MS = 200;
const NO_PAGES: LoadedPage[] = [];

const itemsOf = (results: LoadedResults) => Array.from(results.values(), ({ item }) => item);

/**
 * Where the rows come from: the browser's index of every result, the server while that index
 * loads, or the server because the project is too large for (or failed to load) an index.
 */
type TaskResultsSource = "index" | "loading" | "server";

export interface TaskResultsIndex {
  source: TaskResultsSource;
  /** The matching rows known now, in order. */
  items: TaskResultListItem[];
  /** Matches by status before the status filter; null when only the server's part is known. */
  statusCounts: Record<string, number> | null;
  /** Whether `items` holds every match; otherwise the view must say it is partial. */
  exhaustive: boolean;
  /** Matches the server counted for its filters; null while unknown. */
  serverTotal: number | null;
  /** Every result of the project; null before the first answer. */
  scopeTotal: number | null;
  /** Results loaded into the index so far. */
  indexedCount: number;
  /** What a refresh would add among the newest `HEAD_SIZE` results, or change. */
  updates: PendingUpdates;
  /** When the rows were loaded, in epoch milliseconds; 0 before. */
  updatedAt: number;
  isLoading: boolean;
  /** Loading failed and there is nothing to show. */
  isError: boolean;
  /** A refresh or a further page failed; the rows on screen are older or incomplete. */
  isRefreshError: boolean;
  isRefreshing: boolean;
  hasMore: boolean;
  /**
   * Whether the browser narrows the server's rows by text. A page may then add no row, so
   * further ones are loaded only on request.
   */
  refinesText: boolean;
  isLoadingMore: boolean;
  loadMore: () => void;
  /** False while the project is not known, when there is nothing to refresh. */
  canRefresh: boolean;
  refresh: () => void;
  /** Ask again for what failed: the further page, or the whole list. */
  retry: () => void;
}

/**
 * The task results that match `criteria`. The first page shows at once. A project of up to
 * `INDEX_MAX_ROWS` results is then loaded in the background and filtered in the browser without
 * further requests; until then, and for a larger project, the server filters and sorts, and the
 * browser narrows its rows by the text the API does not know. An index that a refresh finds
 * grown by a chunk keeps its rows on screen while the rest loads.
 */
export function useTaskResultsIndex(
  criteria: TaskResultsCriteria,
  resultScope: ResultScope,
): TaskResultsIndex {
  const { key: scopeKey, projectId } = resultScope;
  const queryClient = useQueryClient();
  // Without a project there is nothing to ask for yet; the other queries wait for this one's answer.
  const hasProject = projectId !== null;
  const scope = useInfiniteQuery({
    ...serverResultsQuery(resultScope, {}),
    enabled: hasProject,
  });
  const scopePages = scope.data?.pages;
  const scopeTotal = scopePages?.[0].total ?? null;
  const scopeResults = useMemo(() => mergeFreshest(scopePages ?? NO_PAGES), [scopePages]);
  // A project that fits the first page needs no further request to be complete.
  const firstPageIsAll =
    scopeTotal !== null && scopeTotal <= INDEX_MAX_ROWS && scopeResults.size >= scopeTotal;
  const fitsIndex = (isLoaded: boolean) =>
    scopeTotal !== null &&
    !firstPageIsAll &&
    scopeTotal <= (isLoaded ? INDEX_KEEP_ROWS : INDEX_MAX_ROWS);

  const index = useInfiniteQuery({
    ...indexQuery(resultScope),
    enabled: ({ state }) => fitsIndex(state.data !== undefined),
  });
  const {
    data: indexData,
    hasNextPage: indexHasNext,
    isFetching: indexFetching,
    isFetchNextPageError: indexChunkFailed,
    fetchNextPage: fetchNextChunk,
  } = index;
  const wantsIndex = fitsIndex(indexData !== undefined);
  const loadedChunks = indexData?.pages.length ?? 0;
  useEffect(() => {
    // The number of chunks is a dependency of its own: a chunk that starts and ends between two
    // renders changes nothing else, and the next one would never be requested.
    if (loadedChunks > 0 && wantsIndex && indexHasNext && !indexFetching && !indexChunkFailed) {
      void fetchNextChunk();
    }
  }, [loadedChunks, wantsIndex, indexHasNext, indexFetching, indexChunkFailed, fetchNextChunk]);
  const indexPages = indexData?.pages;
  const indexResults = useMemo(() => mergeFreshest(indexPages ?? NO_PAGES), [indexPages]);
  // Only a short chunk is the end of the list. An index that stopped at its size limit instead
  // may lack results whatever the project's size was, as that was counted before the chunks.
  const indexEnded =
    !!indexPages &&
    !indexHasNext &&
    indexPages[indexPages.length - 1].items.length < INDEX_CHUNK_SIZE;
  const indexComplete = wantsIndex && indexEnded;
  const indexFailed = indexChunkFailed || (index.isError && !indexData);
  // Stopped at its size limit, with possibly more results beyond.
  const indexCut = !!indexData && !indexHasNext && !indexEnded;

  // The complete list as it was before the last refresh. When the project has grown by a chunk
  // since, these rows stay until the added chunk has loaded, or the list would shrink meanwhile.
  const [kept, setKept] = useState<{ scopeKey: string; pages: LoadedPage[] } | null>(null);
  const keptPages = kept?.scopeKey === scopeKey ? kept.pages : null;
  const isRegrowing = wantsIndex && !indexComplete && !indexCut && keptPages !== null;

  let source: TaskResultsSource = "server";
  if (firstPageIsAll || indexComplete) source = "index";
  else if (scopeTotal === null) source = scope.isError ? "server" : "loading";
  else if (isRegrowing || (wantsIndex && !indexCut && !indexFailed)) source = "loading";
  const isLocal = source === "index";
  /** The browser holds the rows and filters them, though some may still be missing. */
  const filtersLocally = isLocal || isRegrowing;

  // Debounced as text, so criteria that change without changing the request, such as when the
  // URL reads them back, do not start the wait again.
  const wantedFilters = JSON.stringify(serverFilters(criteria));
  const [debouncedFilters] = useDebouncedValue(wantedFilters, { wait: SERVER_QUERY_DEBOUNCE_MS });
  const settling = debouncedFilters !== wantedFilters;
  const { sortOrder } = criteria;
  const listParams = useMemo(() => {
    const params: ServerListParams = JSON.parse(debouncedFilters) as ServerFilters;
    return sortOrder === "asc" ? { ...params, sort_order: sortOrder } : params;
  }, [debouncedFilters, sortOrder]);
  // Without a filter or another order, this is the same query as `scope`.
  const isScopeList = Object.keys(listParams).length === 0;
  const server = useInfiniteQuery({
    ...serverResultsQuery(resultScope, listParams),
    enabled: hasProject && !filtersLocally,
    // Keep the previous filters' rows, refined below, while the next answer loads, but never
    // show those of another project.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey.includes(scopeKey) ? previous : undefined,
  });
  const serverPages = server.data?.pages;
  const serverResults = useMemo(() => mergeFreshest(serverPages ?? NO_PAGES), [serverPages]);

  const serverAnswered = !!serverPages && !server.isPlaceholderData;

  const localResults = useMemo(() => {
    if (firstPageIsAll) return scopeResults;
    if (!isRegrowing) return indexResults;
    return mergeFreshest([...(keptPages ?? []), ...(scopePages ?? []), ...(indexPages ?? [])]);
  }, [firstPageIsAll, isRegrowing, scopeResults, indexResults, keptPages, scopePages, indexPages]);
  const shownResults = filtersLocally ? localResults : serverResults;
  const shownRows = useMemo(() => itemsOf(shownResults), [shownResults]);
  const { items, statusCounts } = useMemo(
    () => filterTaskResultsWithCounts(shownRows, criteria),
    [shownRows, criteria],
  );
  // A filtered server list lacks most of the project, so its first page tells what is new.
  const knownResults = filtersLocally ? localResults : scopeResults;

  // A refresh reloads the index whatever the filters, so there the newest results of the whole
  // project count. A list from the server is refreshed as it is filtered, and polled likewise.
  const polledFilters = useMemo(() => {
    if (source !== "server") return {};
    const { sort_order: _sortOrder, ...filters } = listParams;
    return filters;
  }, [source, listParams]);
  const pollsProject = Object.keys(polledFilters).length === 0;
  const isOldestFirst = !filtersLocally && sortOrder === "asc";
  // The first page of a list, newest first, has just answered what its newest results are.
  let newestPage: LoadedPage | undefined;
  if (pollsProject) newestPage = scopePages?.[0];
  else if (serverAnswered && !isOldestFirst) newestPage = serverPages[0];
  const pollsList = pollsProject ? scopePages !== undefined : serverAnswered;
  const { data: headData } = useQuery({
    ...headQuery(resultScope, polledFilters),
    enabled: pollsList,
    initialData: () => newestPage && headOf(newestPage),
    initialDataUpdatedAt: newestPage?.requestedAt,
  });
  const head = useMemo(() => {
    if (!pollsList || !newestPage) return pollsList ? headData : undefined;
    // A list refreshed since the last poll answers for it.
    const isCurrent = headData && headData.requestedAt >= newestPage.requestedAt;
    return isCurrent ? headData : headOf(newestPage);
  }, [pollsList, headData, newestPage]);

  // The newest results do not show that an older one has ended, so the running ones are asked
  // for as well while the view has any that the newest results leave out.
  const allRunning = useMemo(
    () => runningResults(shownResults, knownResults),
    [shownResults, knownResults],
  );
  const running = useMemo(() => {
    // Whatever the status filter: a result that ends may enter the list as well as leave it.
    const anyStatus = { ...criteria, status: "all" };
    const relevant = filterTaskResultsWithCounts(itemsOf(allRunning), anyStatus).items;
    const ids = new Set(relevant.map((item) => item.task_id));
    return new Map([...allRunning].filter(([taskId]) => ids.has(taskId)));
  }, [allRunning, criteria]);
  const pollsRunning = useMemo(() => {
    const newest = new Set(head?.items.map((item) => item.task_id));
    return !!head && [...running.keys()].some((taskId) => !newest.has(taskId));
  }, [head, running]);
  const { data: stillRunning } = useQuery({ ...runningQuery(resultScope), enabled: pollsRunning });

  const newestKnownMs = isOldestFirst ? parseTime(scopePages?.[0].items[0]?.start_at) : undefined;
  const updates = useMemo(
    () =>
      countPendingUpdates({
        head,
        shown: shownResults,
        known: knownResults,
        changed: changedRunningResults(stillRunning, running),
        newestKnownMs,
      }),
    [head, shownResults, knownResults, stillRunning, running, newestKnownMs],
  );

  const answered = serverAnswered && !settling;
  // While the browser filters, only the unfiltered list, which every refresh reloads, is current.
  const serverTotal = answered && (isScopeList || !filtersLocally) ? serverPages[0].total : null;
  const refinesText = !!criteria.includeText.trim() || !!criteria.excludeText.trim();

  const refetchScope = scope.refetch;
  const refetchIndex = index.refetch;
  const refetchServer = server.refetch;
  const showsScope = filtersLocally ? firstPageIsAll : isScopeList;
  const completePages = firstPageIsAll ? scopePages : indexPages;
  const refresh = useCallback(() => {
    // `refetch` ignores `enabled`, so it would ask for the results of no known project.
    if (!projectId) return;
    if (isLocal && completePages) setKept({ scopeKey, pages: completePages });
    // Lists of other filters are out of date as well. Those nobody shows are dropped, so that one
    // opened next starts from the refreshed rows instead of its old ones; the rest, such as the
    // Classic view's, reload when they are next used. The lists shown here are asked for below.
    queryClient.removeQueries({
      queryKey: scopeRoot(resultScope),
      predicate: (query) => query.getObserversCount() === 0,
    });
    void queryClient.invalidateQueries({
      queryKey: getListTaskResultsQueryKey(),
      refetchType: "none",
    });
    void invalidateBrowseResource(queryClient, projectId, "/task-results", {
      refetchType: "none",
    });
    // The result open beside the list reloads with it.
    void invalidateBrowseResource(queryClient, projectId, "/tasks");
    if (!showsScope) {
      // Only the first page is needed to know the project's size and newest results.
      queryClient.setQueryData(serverResultsQuery(resultScope, {}).queryKey, (data) =>
        data ? { pages: data.pages.slice(0, 1), pageParams: data.pageParams.slice(0, 1) } : data,
      );
    }
    void refetchScope();
    if (wantsIndex) void refetchIndex();
    if (!filtersLocally && !showsScope) void refetchServer();
  }, [
    queryClient,
    resultScope,
    scopeKey,
    projectId,
    showsScope,
    wantsIndex,
    isLocal,
    filtersLocally,
    completePages,
    refetchScope,
    refetchIndex,
    refetchServer,
  ]);

  const {
    hasNextPage,
    isFetchingNextPage,
    isFetching: serverFetching,
    isFetchNextPageError,
    fetchNextPage,
  } = server;
  // While the index loads, it brings the remaining rows itself.
  const hasMore = source === "server" && hasNextPage && answered;
  const loadMore = useCallback(() => {
    // Scrolling and a returning position may both ask at once, which is still one request.
    if (hasMore && !serverFetching) void fetchNextPage({ cancelRefetch: false });
  }, [hasMore, serverFetching, fetchNextPage]);

  const local = firstPageIsAll || !indexData ? scope : index;
  const current = filtersLocally ? local : server;
  return {
    source,
    items,
    statusCounts: filtersLocally
      ? statusCounts
      : answered && !refinesText
        ? serverPages[0].status_counts
        : null,
    exhaustive: isLocal || (answered && !hasNextPage && serverResults.size >= (serverTotal ?? 0)),
    serverTotal,
    scopeTotal,
    indexedCount: indexResults.size,
    updates,
    updatedAt: current.dataUpdatedAt,
    isLoading: !filtersLocally && !server.data && !server.isError,
    isError: !filtersLocally && !server.data && server.isError,
    isRefreshError: (isRegrowing && indexFailed) || (!!current.data && current.isError),
    isRefreshing: isRegrowing
      ? indexFetching
      : current.isFetching && !!current.data && !current.isFetchingNextPage,
    hasMore,
    refinesText,
    isLoadingMore: isFetchingNextPage,
    loadMore,
    canRefresh: hasProject,
    refresh,
    retry: hasMore && isFetchNextPageError ? loadMore : refresh,
  };
}
