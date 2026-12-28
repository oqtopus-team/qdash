import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";

import { getGetTaskResultQueryKey } from "@/client/task/task";
import {
  addLiveSnapshot,
  type LoadedPage,
  type LoadedResults,
  type PendingResults,
  type ResultSnapshot,
} from "@/features/task-results/browse/loadedResults";
import {
  HEAD_SIZE,
  type LiveList,
  liveResultsQuery,
} from "@/features/task-results/browse/taskResultsQueries";
import { figureVersion, type ResultScope } from "@/lib/browse/figureRenditionCache";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { invalidateBrowseResource } from "@/lib/browse/invalidation";
import type { TaskResultListItem } from "@/schemas";

const NO_SNAPSHOTS: ResultSnapshot[] = [];

interface LiveResults {
  snapshots: readonly ResultSnapshot[];
  /** When a poll last left the list up to date, in epoch milliseconds; 0 before. */
  mergedAt: number;
}

/**
 * The polled results merged into a list since it was loaded at `loadedAt`. The list as it was
 * loaded answers for everything asked for before it.
 */
export function useLiveResults(
  scope: ResultScope,
  list: LiveList,
  loadedAt: number | undefined,
): LiveResults {
  const { data } = useQuery(liveResultsQuery(scope, list));
  const snapshots = useMemo(() => {
    if (!data || loadedAt === undefined) return NO_SNAPSHOTS;
    const fresh = data.snapshots.filter(({ requestedAt }) => requestedAt > loadedAt);
    return fresh.length > 0 ? fresh : NO_SNAPSHOTS;
  }, [data, loadedAt]);
  return { snapshots, mergedAt: loadedAt === undefined ? 0 : (data?.mergedAt ?? 0) };
}

/** Remembers additions to the project that `recorded` lacks, for the lists opened next. */
export function useRecordAdditions(
  scope: ResultScope,
  scopeLoadedAt: number,
  recorded: LoadedResults,
  additions: LoadedResults,
): void {
  const queryClient = useQueryClient();
  useEffect(() => {
    const missing = [...additions].filter(([taskId]) => !recorded.has(taskId));
    if (missing.length === 0) return;
    const byRequest = new Map<number, TaskResultListItem[]>();
    for (const [, { item, requestedAt }] of missing) {
      byRequest.set(requestedAt, [...(byRequest.get(requestedAt) ?? []), item]);
    }
    const added = Array.from(byRequest, ([requestedAt, items]) => ({ items, requestedAt }));
    queryClient.setQueryData(liveResultsQuery(scope, "project").queryKey, (live) => {
      const kept = (live?.snapshots ?? NO_SNAPSHOTS).filter(
        ({ requestedAt }) => requestedAt > scopeLoadedAt,
      );
      return { snapshots: [...kept, ...added], mergedAt: 0 };
    });
  }, [queryClient, scope, scopeLoadedAt, recorded, additions]);
}

interface LiveMergeOptions {
  enabled: boolean;
  scope: ResultScope;
  list: LiveList;
  loadedAt: number | undefined;
  /** The newest results, as a poll or a reloaded list has them, and what they would change. */
  head: LoadedPage | undefined;
  /** When the latest answered poll was asked for, which a reloaded list does not move. */
  polledAt: number;
  stillRunning: LoadedPage | undefined;
  pending: PendingResults;
  /** The results the changes are compared with. */
  shown: LoadedResults;
  known: LoadedResults;
  /** A list request is on its way, whose answer may make a reload unnecessary. */
  isFetching: boolean;
  refresh: () => void;
}

/**
 * While enabled, merges what the polls found into the list without a request of its own. The list
 * is reloaded only when the polls cannot tell everything: more results arrived than `head`
 * holds, or a running result ended outside it. A reload that fails, in whole or in part, is
 * tried again only after a poll asked for later.
 */
export function useLiveMerge({
  enabled,
  scope,
  list,
  loadedAt,
  head,
  polledAt,
  stillRunning,
  pending,
  shown,
  known,
  isFetching,
  refresh,
}: LiveMergeOptions): void {
  const queryClient = useQueryClient();
  const reloadedAt = useRef(0);

  useEffect(() => {
    if (!enabled || loadedAt === undefined) return;
    const freshHead = head && head.requestedAt > loadedAt ? head : undefined;
    const freshRunning = stillRunning && stillRunning.requestedAt > loadedAt ? stillRunning : null;
    if (!freshHead && !freshRunning) return;

    const hasGap = !!freshHead && pending.added.length >= HEAD_SIZE;
    const inHead = new Set(head?.items.map((item) => item.task_id));
    const changedRunning: TaskResultListItem[] = [];
    let hasEnded = false;
    if (freshRunning) {
      const running = new Map(freshRunning.items.map((item) => [item.task_id, item]));
      for (const taskId of pending.changedRunning) {
        const item = running.get(taskId);
        if (item) changedRunning.push(item);
        else if (!inHead.has(taskId)) hasEnded = true;
      }
    }

    // Rows on both sides of a gap would look complete, so there only the reload brings them.
    if (!hasGap) {
      const updated = [...(freshHead ? pending.updated : []), ...changedRunning];
      const snapshots: ResultSnapshot[] = [];
      if (freshRunning && changedRunning.length > 0) {
        snapshots.push({ items: changedRunning, requestedAt: freshRunning.requestedAt });
      }
      const fromHead = [...pending.added, ...pending.updated];
      if (freshHead && fromHead.length > 0) {
        snapshots.push({ items: fromHead, requestedAt: freshHead.requestedAt });
      }
      const mergedAt = hasEnded ? 0 : (freshHead?.requestedAt ?? 0);
      const { queryKey } = liveResultsQuery(scope, list);
      queryClient.setQueryData(queryKey, (live) => {
        if (snapshots.length === 0 && mergedAt <= (live?.mergedAt ?? 0)) return live;
        return {
          snapshots: snapshots.reduce(
            addLiveSnapshot,
            (live?.snapshots ?? NO_SNAPSHOTS).filter(({ requestedAt }) => requestedAt > loadedAt),
          ),
          mergedAt: Math.max(mergedAt, live?.mergedAt ?? 0),
        };
      });
      const hasNewFigures = updated.some((item) => {
        const before = shown.get(item.task_id) ?? known.get(item.task_id);
        return before && figureVersion(before.item) !== figureVersion(item);
      });
      if (hasNewFigures) figurePreviewCache.clearFailures();
      if (scope.projectId) {
        // One of them may be open beside the list.
        for (const { task_id } of updated) {
          const [path] = getGetTaskResultQueryKey(task_id);
          void invalidateBrowseResource(queryClient, scope.projectId, path);
        }
      }
    }

    if ((hasGap || hasEnded) && !isFetching && polledAt > reloadedAt.current) {
      reloadedAt.current = Date.now();
      figurePreviewCache.clearFailures();
      refresh();
    }
  }, [
    enabled,
    queryClient,
    scope,
    list,
    loadedAt,
    head,
    polledAt,
    stillRunning,
    pending,
    shown,
    known,
    isFetching,
    refresh,
  ]);
}
