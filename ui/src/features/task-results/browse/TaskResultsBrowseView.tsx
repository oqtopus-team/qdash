import { XCircle } from "lucide-react";
import { useCallback, useRef, useState } from "react";

import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { RefreshErrorAlert } from "@/components/ui/RefreshErrorAlert";
import { BrowseFilterBar } from "@/features/task-results/browse/BrowseFilterBar";
import { criteriaKey } from "@/features/task-results/browse/browseSearchParams";
import { BrowseStatusBar } from "@/features/task-results/browse/BrowseStatusBar";
import { BROWSE_ROW_HEIGHT, BrowseTable } from "@/features/task-results/browse/BrowseTable";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { DEFAULT_CRITERIA } from "@/features/task-results/browse/taskResultsFilter";
import { INDEX_CHUNK_SIZE } from "@/features/task-results/browse/taskResultsQueries";
import { useAutoUpdate } from "@/features/task-results/browse/useAutoUpdate";
import { useBrowsePosition } from "@/features/task-results/browse/useBrowsePosition";
import {
  useFigureCacheScope,
  useResultScope,
} from "@/features/task-results/browse/useFigurePreviewUrl";
import { useLiveCriteria } from "@/features/task-results/browse/useLiveCriteria";
import {
  type TaskResultsIndex,
  useTaskResultsIndex,
} from "@/features/task-results/browse/useTaskResultsIndex";

interface TaskResultsBrowseViewProps {
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
}

/**
 * Compact list of task results with their figures: filters apply as they change, and pointing at
 * or focusing a thumbnail enlarges it in place.
 */
export function TaskResultsBrowseView({ selectedTaskId, onSelect }: TaskResultsBrowseViewProps) {
  const scope = useResultScope();
  useFigureCacheScope(scope);
  const scopeKey = scope.key;
  const live = useLiveCriteria();
  const { criteria } = live;
  const [autoUpdate, setAutoUpdate] = useAutoUpdate();
  // Rows added above would move the enlarged figure's thumbnail away from the pointer.
  const [isPreviewOpen, setIsPreviewOpen] = useState(false);
  const index = useTaskResultsIndex(criteria, scope, autoUpdate && !isPreviewOpen);
  const { items, loadMore } = index;

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const filtersKey = criteriaKey(criteria);
  // A failed page is asked for again by its Retry button only.
  const canLoadMore = index.hasMore && !index.isRefreshError;
  const onScroll = useBrowsePosition({
    listKey: `${scopeKey}?${filtersKey}`,
    scrollRef,
    items,
    rowHeight: BROWSE_ROW_HEIGHT,
    settled: index.source !== "loading" && !index.isLoading && !index.isLoadingMore,
    canLoadMore,
    pageSize: INDEX_CHUNK_SIZE,
    loadMore,
    selectedTaskId,
    onSelect,
  });

  const refreshIndex = index.refresh;
  const refresh = useCallback(() => {
    figurePreviewCache.clearFailures();
    refreshIndex();
  }, [refreshIndex]);

  const hasFilters =
    filtersKey !== criteriaKey({ ...DEFAULT_CRITERIA, sortOrder: criteria.sortOrder });
  // Scrolling asks for no page the text filters may leave empty, or a rare word would load the
  // whole project unasked.
  const loadsOnScroll = canLoadMore && !index.isLoadingMore && !index.refinesText;

  return (
    <section aria-label="Compact preview" className="flex min-h-0 flex-1 flex-col">
      <BrowseFilterBar live={live} hasFilters={hasFilters} statusCounts={index.statusCounts}>
        <BrowseStatusBar
          index={index}
          onRefresh={refresh}
          autoUpdate={autoUpdate}
          onAutoUpdateChange={setAutoUpdate}
        />
      </BrowseFilterBar>

      {index.isRefreshError && (
        <RefreshErrorAlert
          className="mb-2"
          message="Could not refresh task results. This list may be out of date or incomplete."
          onRetry={index.retry}
          retrying={index.isRefreshing || index.isLoadingMore}
        />
      )}

      {index.isError ? (
        <ErrorCard
          title="Could not load task results"
          message="The request failed. Check the connection and try again."
          onRetry={refresh}
        />
      ) : index.isLoading ? (
        <div className="flex justify-center py-16">
          <span className="loading loading-spinner loading-lg" aria-label="Loading task results" />
        </div>
      ) : items.length === 0 ? (
        <BrowseEmptyState index={index} hasFilters={hasFilters} onClear={live.clearAll} />
      ) : (
        <>
          <BrowseTable
            items={items}
            scopeKey={scopeKey}
            scrollRef={scrollRef}
            selectedTaskId={selectedTaskId}
            onSelect={onSelect}
            onScroll={onScroll}
            onEndInView={loadsOnScroll ? loadMore : undefined}
            onPreviewOpenChange={setIsPreviewOpen}
            sortOrder={criteria.sortOrder}
            onSortOrderChange={(sortOrder) => live.update({ sortOrder })}
          />
          {index.source === "server" && !index.exhaustive && (
            <div className="mt-2 flex min-h-8 items-center gap-3 text-xs text-base-content/70">
              {index.hasMore && <LoadMoreButton index={index} />}
              {index.refinesText && (
                <p>Include and Exclude cover only the results loaded so far.</p>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}

function LoadMoreButton({ index }: { index: TaskResultsIndex }) {
  return (
    <button
      type="button"
      className="btn btn-sm"
      onClick={index.loadMore}
      disabled={index.isLoadingMore}
    >
      {index.isLoadingMore ? "Loading more results…" : "Load more results"}
    </button>
  );
}

function BrowseEmptyState({
  index,
  hasFilters,
  onClear,
}: {
  index: TaskResultsIndex;
  hasFilters: boolean;
  onClear: () => void;
}) {
  if (!index.exhaustive) {
    return (
      <EmptyState
        title={index.isRefreshing ? "Searching…" : "No matches in the results loaded so far"}
        description={
          index.source === "loading"
            ? "The index of this project's results is still loading"
            : "Include and Exclude cover only the results loaded so far"
        }
        emoji="hourglass"
        action={index.hasMore ? <LoadMoreButton index={index} /> : undefined}
      />
    );
  }
  if (!hasFilters) {
    return (
      <EmptyState
        title="No task results yet"
        description="Results appear here after an execution runs a task"
        emoji="empty"
      />
    );
  }
  return (
    <EmptyState
      title="No task results match these filters"
      description="Change the status or filters, or clear them to see every result"
      emoji="magnifying-glass"
      action={
        <button type="button" className="btn btn-sm" onClick={onClear}>
          <XCircle data-icon="inline-start" aria-hidden="true" />
          Clear filters
        </button>
      }
    />
  );
}
