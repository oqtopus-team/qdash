import type { ExecutionGraphNode, ListTaskResultsParams } from "@/schemas";

/** Status order for listing and filtering a node's tasks, the most urgent first. */
const NODE_STATUS_ORDER = [
  "running",
  "failed",
  "scheduled",
  "cancelled",
  "completed",
  "skipped",
] as const;

type CountedStatus = (typeof NODE_STATUS_ORDER)[number];

const isCountedStatus = (status: string): status is CountedStatus =>
  (NODE_STATUS_ORDER as readonly string[]).includes(status);

/**
 * How many of a node's tasks have `status`, or null for one the graph does not count, such as
 * `pending`.
 */
export function nodeStatusCount(node: ExecutionGraphNode, status: string): number | null {
  return isCountedStatus(status) ? (node[status] ?? 0) : null;
}

/** A node's tasks by status as the graph counts them, without the statuses no task has. */
export function nodeStatusCounts(node: ExecutionGraphNode): Record<string, number> {
  return Object.fromEntries(
    NODE_STATUS_ORDER.map((status) => [status, node[status] ?? 0] as const).filter(
      ([, count]) => count > 0,
    ),
  );
}

/** The statuses some task has, the most urgent first and any the graph does not count last. */
export function orderedStatuses(statusCounts: Readonly<Record<string, number>>): string[] {
  const present = Object.keys(statusCounts).filter((status) => statusCounts[status] > 0);
  return [
    ...NODE_STATUS_ORDER.filter((status) => present.includes(status)),
    ...present.filter((status) => !isCountedStatus(status)).sort(),
  ];
}

/**
 * The task results of one graph node, oldest first. `executionId` is the graph's own ID. Only the
 * node's ID selects them exactly: a call without a step, the same call of a step and results
 * recorded without a call can share every name.
 */
export function nodeTaskResultsParams(
  executionId: string,
  { node_id }: Pick<ExecutionGraphNode, "node_id">,
) {
  return {
    execution_id: executionId,
    graph_node_id: node_id,
    sort_order: "asc",
  } as const satisfies ListTaskResultsParams;
}
