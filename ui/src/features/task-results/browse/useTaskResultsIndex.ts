import { useDebouncedValue } from "@tanstack/react-pacer";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState } from "react";

import { getListTaskResultsQueryKey } from "@/client/task-result/task-result";
import {
  addCounts,
  countedCriteria,
  liveCountChange,
  projectAdditions,
} from "@/features/task-results/browse/liveCounts";
import {
  changedRunningResults,
  countPendingUpdates,
  type LoadedPage,
  type LoadedResults,
  mergeFreshest,
  pendingResults,
  type PendingUpdates,
  type ResultSnapshot,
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
  type LiveList,
  runningQuery,
  scopeRoot,
  type ServerFilters,
  serverFilters,
  type ServerListParams,
  serverResultsQuery,
} from "@/features/task-results/browse/taskResultsQueries";
import {
  useLiveMerge,
  useLiveResults,
  useRecordAdditions,
} from "@/features/task-results/browse/useLiveResults";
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
  /** When the rows were loaded or last brought up to date, in epoch milliseconds; 0 before. */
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
 * grown by a chunk keeps its rows on screen while the rest loads. With `mergesUpdates`, what the
 * polls find joins the rows by itself; without it, `updates` tells what a refresh would bring.
 */
export function useTaskResultsIndex(
  criteria: TaskResultsCriteria,
  resultScope: ResultScope,
  mergesUpdates: boolean,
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
  const [kept, setKept] = useState<{ scopeKey: string; pages: ResultSnapshot[] } | null>(null);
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

  const localPages = useMemo(() => {
    if (firstPageIsAll) return scopePages ?? NO_PAGES;
    if (!isRegrowing) return indexPages ?? NO_PAGES;
    return [...(keptPages ?? []), ...(scopePages ?? []), ...(indexPages ?? [])];
  }, [firstPageIsAll, isRegrowing, keptPages, scopePages, indexPages]);
  /** The list as it was loaded, before the polls add to it. */
  const loadedPages = filtersLocally ? localPages : (serverPages ?? NO_PAGES);
  const loadedResults = useMemo(() => {
    if (!filtersLocally) return serverResults;
    if (firstPageIsAll) return scopeResults;
    return isRegrowing ? mergeFreshest(localPages) : indexResults;
  }, [
    filtersLocally,
    firstPageIsAll,
    isRegrowing,
    serverResults,
    scopeResults,
    indexResults,
    localPages,
  ]);
  let listStart: LoadedPage | undefined;
  if (!filtersLocally) listStart = serverAnswered ? serverPages[0] : undefined;
  else listStart = (firstPageIsAll ? undefined : indexPages?.[0]) ?? scopePages?.[0];
  const loadedAt = listStart?.requestedAt;
  const liveList: LiveList = filtersLocally ? "local" : listParams;
  const live = useLiveResults(resultScope, liveList, loadedAt);

  // Results recorded since the project was counted, seen in this or another list.
  const scopeLoadedAt = scopePages?.[0].requestedAt;
  const { snapshots: recordedSnapshots } = useLiveResults(resultScope, "project", scopeLoadedAt);
  const recorded = useMemo(() => mergeFreshest(recordedSnapshots), [recordedSnapshots]);
  /** What was known of the project's newest results when the list was counted. */
  const knownAtLoad = useMemo(() => {
    const seenBefore = recordedSnapshots.filter(
      ({ requestedAt }) => loadedAt !== undefined && requestedAt <= loadedAt,
    );
    return seenBefore.length > 0
      ? mergeFreshest([...(scopePages ?? NO_PAGES), ...seenBefore])
      : scopeResults;
  }, [recordedSnapshots, loadedAt, scopePages, scopeResults]);

  const isOldestFirst = !filtersLocally && sortOrder === "asc";
  // The newest results do not follow on the rows of an oldest-first list before its end is loaded.
  const endsBeforeNewest = isOldestFirst && server.hasNextPage;
  const shownResults = useMemo(() => {
    if (live.snapshots.length === 0) return loadedResults;
    const snapshots = endsBeforeNewest
      ? live.snapshots.map(({ items: liveItems, requestedAt }) => ({
          items: liveItems.filter((item) => loadedResults.has(item.task_id)),
          requestedAt,
        }))
      : live.snapshots;
    return mergeFreshest([...loadedPages, ...snapshots]);
  }, [live.snapshots, loadedResults, loadedPages, endsBeforeNewest]);
  const shownRows = useMemo(() => itemsOf(shownResults), [shownResults]);
  const { items, statusCounts } = useMemo(
    () => filterTaskResultsWithCounts(shownRows, criteria),
    [shownRows, criteria],
  );
  // A filtered server list lacks most of the project, so its first page tells what is new.
  const knownResults = useMemo(() => {
    if (filtersLocally) return shownResults;
    // An oldest-first list has counted what was seen before it, though it has not loaded it yet.
    const known = isOldestFirst ? knownAtLoad : scopeResults;
    if (live.snapshots.length === 0) return known;
    const merged = new Map(known);
    for (const [taskId, result] of mergeFreshest(live.snapshots)) {
      const current = merged.get(taskId);
      if (!current || result.requestedAt >= current.requestedAt) merged.set(taskId, result);
    }
    return merged;
  }, [filtersLocally, shownResults, isOldestFirst, knownAtLoad, scopeResults, live.snapshots]);

  // A refresh reloads the index whatever the filters, so there the newest results of the whole
  // project count. A list from the server is refreshed as it is filtered, and polled likewise.
  const polledFilters = useMemo(() => {
    if (source !== "server") return {};
    const { sort_order: _sortOrder, ...filters } = listParams;
    return filters;
  }, [source, listParams]);
  const pollsProject = Object.keys(polledFilters).length === 0;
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

  const newestInScopeMs = parseTime(scopePages?.[0].items[0]?.start_at);
  const newestKnownMs = isOldestFirst ? newestInScopeMs : undefined;
  const pending = useMemo(
    () =>
      pendingResults({
        head,
        shown: shownResults,
        known: knownResults,
        changed: changedRunningResults(stillRunning, running),
        newestKnownMs,
      }),
    [head, shownResults, knownResults, stillRunning, running, newestKnownMs],
  );
  const updates = useMemo(() => countPendingUpdates(pending), [pending]);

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
    if (isLocal && completePages)
      setKept({ scopeKey, pages: [...completePages, ...live.snapshots] });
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
    live.snapshots,
    showsScope,
    wantsIndex,
    isLocal,
    filtersLocally,
    completePages,
    refetchScope,
    refetchIndex,
    refetchServer,
  ]);

  useLiveMerge({
    enabled: mergesUpdates,
    scope: resultScope,
    list: liveList,
    loadedAt,
    head,
    polledAt: Math.max(headData?.requestedAt ?? 0, stillRunning?.requestedAt ?? 0),
    stillRunning,
    pending,
    shown: shownResults,
    known: knownResults,
    isFetching: scope.isFetching || indexFetching || server.isFetching,
    refresh,
  });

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

  const oldestPage = scopePages?.[scopePages.length - 1].items;
  const oldestInScope = oldestPage?.[oldestPage.length - 1];
  // Whatever a complete first page lacks is an addition. A result without a start comes last.
  const oldestInScopeMs =
    scopeTotal !== null && scopeResults.size >= scopeTotal
      ? Number.NEGATIVE_INFINITY
      : parseTime(oldestInScope?.start_at);
  const additions = useMemo(
    () =>
      scopeLoadedAt === undefined
        ? recorded
        : projectAdditions({
            inScope: scopeResults,
            scopeLoadedAt,
            oldestInScopeMs,
            recorded,
            lists: [shownResults, knownResults],
          }),
    [scopeResults, scopeLoadedAt, oldestInScopeMs, recorded, shownResults, knownResults],
  );
  useRecordAdditions(resultScope, scopeLoadedAt ?? 0, recorded, additions);

  // The oldest-first list of the whole project counts the same results as `scope`, only later.
  const isOldestOfScope = isOldestFirst && Object.keys(listParams).length === 1;
  const seenBeforeList = recordedSnapshots.reduce(
    (seen, { items: added, requestedAt }) =>
      loadedAt !== undefined && requestedAt <= loadedAt ? seen + added.length : seen,
    0,
  );
  const countedUnseen =
    isOldestOfScope && serverAnswered && scopeTotal !== null
      ? Math.max(0, serverPages[0].total - scopeTotal - seenBeforeList)
      : null;
  const liveChange = useMemo(
    () =>
      liveCountChange({
        live: mergeFreshest(live.snapshots),
        loaded: loadedResults,
        knownAtLoad,
        newestInScopeMs,
        isOldestFirst,
        loadedAt: loadedAt ?? 0,
        countedUnseen,
        recorded,
        criteria,
      }),
    [
      live.snapshots,
      loadedResults,
      knownAtLoad,
      newestInScopeMs,
      isOldestFirst,
      loadedAt,
      countedUnseen,
      recorded,
      criteria,
    ],
  );
  // A list loaded to its end is counted by its rows, as its last pages may hold results recorded
  // after the server counted it.
  const serverComplete =
    answered && !filtersLocally && !hasNextPage && serverResults.size >= serverPages[0].total;
  const counted = useMemo(
    () =>
      serverComplete ? filterTaskResultsWithCounts(shownRows, countedCriteria(criteria)) : null,
    [serverComplete, shownRows, criteria],
  );
  const liveServerTotal =
    counted?.items.length ?? (serverTotal === null ? null : serverTotal + liveChange.matches);
  // No filter matches more results than the project has.
  const liveScopeTotal =
    scopeTotal === null
      ? null
      : Math.max(
          scopeTotal + additions.size,
          isLocal ? shownResults.size : 0,
          filtersLocally ? 0 : (liveServerTotal ?? 0),
        );
  const serverStatusCounts = () => {
    if (!answered || refinesText) return null;
    if (counted && criteria.status === "all") return counted.statusCounts;
    const counts = addCounts(serverPages[0].status_counts, liveChange.byStatus);
    return counted ? { ...counts, [criteria.status]: counted.items.length } : counts;
  };

  const local = firstPageIsAll || !indexData ? scope : index;
  const current = filtersLocally ? local : server;
  return {
    source,
    items,
    statusCounts: filtersLocally ? statusCounts : serverStatusCounts(),
    exhaustive: isLocal || serverComplete,
    // The browser's list is the whole project's.
    serverTotal: filtersLocally && serverTotal !== null ? liveScopeTotal : liveServerTotal,
    scopeTotal: liveScopeTotal,
    indexedCount: indexResults.size,
    updates,
    updatedAt: Math.max(current.dataUpdatedAt, live.mergedAt),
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
