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

/** Whether an execution graph counts the result in the node `nodeId` names, as the API matches it. */
function isInGraphNode({ invocation, task_name }: TaskResultListItem, nodeId: string): boolean {
  let key: unknown;
  try {
    key = JSON.parse(nodeId);
  } catch {
    return false;
  }
  if (!Array.isArray(key) || key.length !== 3) return false;
  // Compared by value: the API escapes characters that JSON.stringify leaves as they are.
  const [kind, stepId, name] = invocation
    ? ["call", invocation.step_id ?? null, invocation.call_id]
    : ["task", null, task_name];
  return key[0] === kind && key[1] === stepId && key[2] === name;
}

/**
 * The API's oldest-first order, the reverse of newest first: `task_id` breaks ties in descending
 * order, and a result without a start comes first.
 */
function compareOldestFirst(a: TaskResultListItem, b: TaskResultListItem): number {
  const byStart =
    (a.start_at ? Date.parse(a.start_at) : 0) - (b.start_at ? Date.parse(b.start_at) : 0);
  if (byStart !== 0) return byStart;
  return a.task_id < b.task_id ? 1 : -1;
}

/**
 * Answers a Task Results request from the recorded list of every result, as
 * `TaskResultService.list_task_results` does: an empty filter is no filter, and the counts by
 * status cover every match of the other filters. The recording is newest first. Time bounds are ignored, because they follow the
 * visitor's clock and the recording does not.
 */
export function filterTaskResults(
  recorded: TaskResultListResponse,
  query: URLSearchParams,
): TaskResultListResponse {
  const message = query.get("message_contains")?.toLowerCase();
  const graphNodeId = query.get("graph_node_id");
  const matches = recorded.items.filter(
    (item) =>
      Object.entries(EXACT_FILTERS).every(([name, valueOf]) => {
        const wanted = query.get(name);
        return !wanted || valueOf(item) === wanted;
      }) &&
      (graphNodeId === null || isInGraphNode(item, graphNodeId)) &&
      (!message || (item.message ?? "").toLowerCase().includes(message)),
  );
  const status_counts: Record<string, number> = {};
  for (const { status } of matches) status_counts[status] = (status_counts[status] ?? 0) + 1;

  const status = query.get("status");
  const items = status ? matches.filter((item) => item.status === status) : matches;
  const ordered = query.get("sort_order") === "asc" ? [...items].sort(compareOldestFirst) : items;
  const skip = Number(query.get("skip") ?? 0);
  const limit = Number(query.get("limit") ?? DEFAULT_LIMIT);
  return {
    items: ordered.slice(skip, skip + limit),
    total: items.length,
    skip,
    limit,
    status_counts,
  };
}
