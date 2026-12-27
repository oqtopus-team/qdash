import { parseTime } from "@/features/task-results/browse/taskResultsFilter";
import type { TaskResultListItem, TaskResultListResponse } from "@/schemas";

/** A page of results with the time it was asked for, which tells the fresher of two copies. */
export interface LoadedPage extends TaskResultListResponse {
  /** Epoch milliseconds. */
  requestedAt: number;
}

interface LoadedResult {
  item: TaskResultListItem;
  requestedAt: number;
}

export type LoadedResults = ReadonlyMap<string, LoadedResult>;

/**
 * The results of the pages by task ID. A result two pages returned, because rows shifted between
 * their requests, counts once, as the page asked for last has it.
 */
export function mergeFreshest(pages: readonly LoadedPage[]): LoadedResults {
  const results = new Map<string, LoadedResult>();
  for (const { items, requestedAt } of pages) {
    for (const item of items) {
      const known = results.get(item.task_id);
      if (!known || requestedAt >= known.requestedAt) {
        results.set(item.task_id, { item, requestedAt });
      }
    }
  }
  return results;
}

/** Whether a result changed in anything its row shows. */
function hasChanged(before: TaskResultListItem, after: TaskResultListItem): boolean {
  return (
    before.status !== after.status ||
    (before.end_at ?? null) !== (after.end_at ?? null) ||
    (before.elapsed_time ?? null) !== (after.elapsed_time ?? null) ||
    (before.figure_count ?? 0) !== (after.figure_count ?? 0) ||
    (before.message ?? "") !== (after.message ?? "") ||
    (before.warnings?.length ?? 0) !== (after.warnings?.length ?? 0)
  );
}

export interface PendingUpdates {
  /** Results no list on hand has. */
  newCount: number;
  /** Results whose row is out of date, such as one that has finished since. */
  updatedCount: number;
}

/** The results that were running when they were loaded, each as `shown` has it, or else `known`. */
export function runningResults(shown: LoadedResults, known: LoadedResults): LoadedResults {
  const running = new Map<string, LoadedResult>();
  for (const results of new Set([shown, known])) {
    for (const [taskId, result] of results) {
      const current = shown.get(taskId) ?? result;
      if (current.item.status === "running") running.set(taskId, current);
    }
  }
  return running;
}

/**
 * The IDs of the `running` results that have changed by `answer`, the newest results still
 * running. One that is missing there has ended, unless it is older than a full answer reaches.
 */
export function changedRunningResults(
  answer: LoadedPage | undefined,
  running: LoadedResults,
): ReadonlySet<string> {
  const changed = new Set<string>();
  if (!answer) return changed;
  const { items, limit, requestedAt } = answer;
  const stillRunning = new Map(items.map((item) => [item.task_id, item]));
  const isEveryRunning = items.length < limit;
  const reachedMs = parseTime(items[items.length - 1]?.start_at);
  for (const [taskId, current] of running) {
    if (requestedAt <= current.requestedAt) continue;
    const latest = stillRunning.get(taskId);
    const isChanged = latest
      ? hasChanged(current.item, latest)
      : isEveryRunning || parseTime(current.item.start_at) > reachedMs;
    if (isChanged) changed.add(taskId);
  }
  return changed;
}

export interface PendingUpdatesInput {
  /** The newest results, as last asked for. */
  head: LoadedPage | undefined;
  /** The rows on screen, looked in first, as they are the ones to update. */
  shown: LoadedResults;
  /** Other results on hand. */
  known: LoadedResults;
  /** Results known to be out of date by other means than `head`. */
  changed?: ReadonlySet<string>;
  /**
   * The start of the newest result on hand, in epoch milliseconds. Pass it when `shown` begins
   * at the oldest results: one of `head` may then be missing only because it is not loaded yet.
   */
  newestKnownMs?: number;
}

/** What a refresh would change. A copy asked for after `head` is not out of date. */
export function countPendingUpdates({
  head,
  shown,
  known,
  changed,
  newestKnownMs = Number.NaN,
}: PendingUpdatesInput): PendingUpdates {
  const updated = new Set(changed);
  let newCount = 0;
  for (const item of head?.items ?? []) {
    const current = shown.get(item.task_id) ?? known.get(item.task_id);
    if (!current) {
      // Negated, so that without a newest result every missing one is new.
      if (!(parseTime(item.start_at) <= newestKnownMs)) newCount += 1;
    } else if (head && head.requestedAt > current.requestedAt && hasChanged(current.item, item)) {
      updated.add(item.task_id);
    }
  }
  return { newCount, updatedCount: updated.size };
}
