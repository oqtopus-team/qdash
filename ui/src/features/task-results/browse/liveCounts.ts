import type { LoadedResults } from "@/features/task-results/browse/loadedResults";
import {
  filterTaskResultsWithCounts,
  parseTime,
  type TaskResultsCriteria,
} from "@/features/task-results/browse/taskResultsFilter";
import type { TaskResultListItem } from "@/schemas";

interface ProjectAdditionsInput {
  /** The project's newest results, loaded with its total at `scopeLoadedAt`. */
  inScope: LoadedResults;
  scopeLoadedAt: number;
  /** Results older than this may be missing from `inScope`; in epoch milliseconds. */
  oldestInScopeMs: number;
  /** Additions seen before, in whichever list. */
  recorded: LoadedResults;
  /** The results on hand now. */
  lists: readonly LoadedResults[];
}

/**
 * The results recorded since the project was counted, whichever list or poll brought them. They
 * belong to the project, so its total does not depend on the filters.
 */
export function projectAdditions({
  inScope,
  scopeLoadedAt,
  oldestInScopeMs,
  recorded,
  lists,
}: ProjectAdditionsInput): LoadedResults {
  const additions = new Map(recorded);
  for (const results of new Set(lists)) {
    for (const [taskId, result] of results) {
      if (result.requestedAt <= scopeLoadedAt || inScope.has(taskId)) continue;
      const isInWindow =
        oldestInScopeMs === Number.NEGATIVE_INFINITY ||
        parseTime(result.item.start_at) > oldestInScopeMs;
      if (isInWindow && !additions.has(taskId)) additions.set(taskId, result);
    }
  }
  return additions;
}

interface LiveCountInput {
  /** The polled results merged into the list since it was loaded. */
  live: LoadedResults;
  /** The list as it was loaded. */
  loaded: LoadedResults;
  /** Other results known when the list was counted, as they were then. */
  knownAtLoad: LoadedResults;
  /** The start of the newest result of the project's first page, in epoch milliseconds. */
  newestInScopeMs: number;
  isOldestFirst: boolean;
  /** When the server counted the list, in epoch milliseconds. */
  loadedAt: number;
  /**
   * How many results an oldest-first list of the whole project counted that were not seen before
   * it; null for a filtered list, whose total has nothing to be compared with.
   */
  countedUnseen: number | null;
  /** The project's additions as they were first seen. */
  recorded: LoadedResults;
  criteria: TaskResultsCriteria;
}

interface LiveCountChange {
  /** By how much the server's total for its filters has changed. */
  matches: number;
  /** The same for its counts by status. */
  byStatus: Record<string, number>;
}

/** The server does not know the text filters, so its totals leave them out. */
export const countedCriteria = (criteria: TaskResultsCriteria): TaskResultsCriteria => ({
  ...criteria,
  includeText: "",
  excludeText: "",
});

/**
 * Those of the `unseen` results that an oldest-first list counted, though it begins at the other
 * end and does not hold them. In a list of the whole project they are its oldest ones. For a
 * filtered list only their times tell, which presumes that the clocks agree.
 */
function countedAtLoad(
  unseen: readonly TaskResultListItem[],
  { countedUnseen, loadedAt, criteria }: LiveCountInput,
): TaskResultListItem[] {
  if (countedUnseen !== null) {
    return [...unseen]
      .sort((a, b) => parseTime(a.start_at) - parseTime(b.start_at))
      .slice(0, countedUnseen);
  }
  // A result joins the list of its status when it ends, and any other list when it starts.
  const joinedAt = (item: TaskResultListItem) =>
    parseTime(criteria.status === "all" ? item.start_at : (item.end_at ?? item.start_at));
  return unseen.filter((item) => joinedAt(item) <= loadedAt);
}

/**
 * How merged results change the totals the server counted when the list was loaded. The polls
 * do not count, as that is slow in a large project.
 */
export function liveCountChange(input: LiveCountInput): LiveCountChange {
  const { live, loaded, knownAtLoad, newestInScopeMs, isOldestFirst, recorded, criteria } = input;
  const before: TaskResultListItem[] = [];
  const after: TaskResultListItem[] = [];
  const unseen: TaskResultListItem[] = [];
  for (const [taskId, { item }] of live) {
    // The last page of an oldest-first list may bring a result its first page did not count.
    const isLate = isOldestFirst && !(parseTime(item.start_at) <= newestInScopeMs);
    const counted = (isLate ? undefined : loaded.get(taskId)) ?? knownAtLoad.get(taskId);
    after.push(item);
    if (counted) before.push(counted.item);
    else if (isOldestFirst) unseen.push(item);
  }
  for (const item of countedAtLoad(unseen, input)) {
    before.push(recorded.get(item.task_id)?.item ?? item);
  }
  const then = filterTaskResultsWithCounts(before, countedCriteria(criteria));
  const now = filterTaskResultsWithCounts(after, countedCriteria(criteria));
  const byStatus = { ...now.statusCounts };
  for (const [status, count] of Object.entries(then.statusCounts)) {
    byStatus[status] = (byStatus[status] ?? 0) - count;
  }
  return { matches: now.items.length - then.items.length, byStatus };
}

export function addCounts(
  counts: Record<string, number>,
  change: Record<string, number>,
): Record<string, number> {
  const sum = { ...counts };
  for (const [status, count] of Object.entries(change)) {
    sum[status] = Math.max(0, (sum[status] ?? 0) + count);
  }
  return sum;
}
