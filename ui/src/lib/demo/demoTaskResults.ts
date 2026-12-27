import type { TaskResultListItem, TaskResultListResponse } from "@/schemas";

const DEFAULT_LIMIT = 50;

/** Filters the Task Results API matches exactly, with the value each compares. */
const EXACT_FILTERS: Record<string, (item: TaskResultListItem) => string | null | undefined> = {
  chip_id: (item) => item.chip_id,
  task_name: (item) => item.task_name,
  qid: (item) => item.qid,
  execution_id: (item) => item.execution_id,
  username: (item) => item.username,
  step_id: (item) => item.invocation?.step_id,
  call_id: (item) => item.invocation?.call_id,
};

/**
 * Answers a Task Results request from the recorded list of every result, as
 * `TaskResultService.list_task_results` does: an empty filter is no filter, and the counts by
 * status cover every match of the other filters. Time bounds are ignored, because they follow the
 * visitor's clock and the recording does not.
 */
export function filterTaskResults(
  recorded: TaskResultListResponse,
  query: URLSearchParams,
): TaskResultListResponse {
  const message = query.get("message_contains")?.toLowerCase();
  const matches = recorded.items.filter(
    (item) =>
      Object.entries(EXACT_FILTERS).every(([name, valueOf]) => {
        const wanted = query.get(name);
        return !wanted || valueOf(item) === wanted;
      }) &&
      (!message || (item.message ?? "").toLowerCase().includes(message)),
  );
  const status_counts: Record<string, number> = {};
  for (const { status } of matches) status_counts[status] = (status_counts[status] ?? 0) + 1;

  const status = query.get("status");
  const items = status ? matches.filter((item) => item.status === status) : matches;
  const skip = Number(query.get("skip") ?? 0);
  const limit = Number(query.get("limit") ?? DEFAULT_LIMIT);
  return {
    items: items.slice(skip, skip + limit),
    total: items.length,
    skip,
    limit,
    status_counts,
  };
}
