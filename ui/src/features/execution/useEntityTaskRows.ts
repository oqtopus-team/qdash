import { useMemo } from "react";

import type { ListTaskResultsParams } from "@/schemas";

import { entityQids, taskRowOf } from "@/features/execution/executionTopologyTasks";
import { useBrowseTaskResultItems } from "@/hooks/useBrowseQueries";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

/** The most task results the API returns at once. */
export const TASK_RESULTS_MAX_LIMIT = 500;

/** Pages read per target, so that one entity never loads an unbounded number of results. */
const MAX_PAGES = 4;

const startTime = (row: ChipTaskRow) => (row.start_at ? Date.parse(row.start_at) : 0);

export interface EntityTaskRows {
  /** The tasks that could be read, oldest first, always with the runs the entity is known by. */
  tasks: ChipTaskRow[];
  /** How many tasks the entity ran, or null while that is unknown. */
  total: number | null;
  isLoading: boolean;
  /** Some of the tasks could not be read, so `tasks` lacks them. */
  isError: boolean;
  /** Every request answered, but the entity ran more tasks than are read. */
  isTruncated: boolean;
}

/**
 * Every task one qubit or coupling ran in an execution, up to `MAX_PAGES` pages per direction. The
 * entity is known by some `runs` of it; nothing is requested while there are none.
 */
export function useEntityTaskRows(
  executionId: string,
  runs: ChipTaskRow[],
  pollInterval: number | false,
): EntityTaskRows {
  const options = { refetchInterval: pollInterval };
  const qids = entityQids(runs);
  const pageOf = (qid: string, page: number): ListTaskResultsParams => ({
    execution_id: executionId,
    qid,
    sort_order: "asc",
    skip: page * TASK_RESULTS_MAX_LIMIT,
    limit: TASK_RESULTS_MAX_LIMIT,
    // The first page tells how many follow.
    include_counts: page === 0,
  });
  // Both directions of a coupling are separate lists, each in order.
  const first = useBrowseTaskResultItems(
    qids.map((qid) => pageOf(qid, 0)),
    options,
  );
  const rest = useBrowseTaskResultItems(
    qids.flatMap((qid, index) => {
      const pages = Math.ceil((first.totals[index] ?? 0) / TASK_RESULTS_MAX_LIMIT);
      return Array.from({ length: Math.max(0, Math.min(pages, MAX_PAGES) - 1) }, (_, page) =>
        pageOf(qid, page + 1),
      );
    }),
    options,
  );

  const tasks = useMemo(() => {
    const byId = new Map(
      [...first.items, ...rest.items].map((item) => [item.task_id, taskRowOf(item)]),
    );
    const unread = runs.filter(({ task_id }) => !task_id || !byId.has(task_id));
    return [...byId.values(), ...unread].sort((a, b) => startTime(a) - startTime(b));
  }, [first.items, rest.items, runs]);

  const isLoading = qids.length > 0 && (first.isLoading || rest.isLoading);
  const isCounted = first.totals.length > 0 && first.totals.every((total) => total !== null);
  const total = isCounted
    ? Math.max(
        first.totals.reduce<number>((sum, count) => sum + (count ?? 0), 0),
        tasks.length,
      )
    : null;
  const isIncomplete = !isLoading && (total === null || tasks.length < total);
  // A failed refresh of tasks that were all read before leaves nothing out.
  const isError = isIncomplete && (first.isError || rest.isError);
  return {
    tasks,
    total,
    isLoading,
    isError,
    isTruncated: isIncomplete && !isError && total !== null,
  };
}
