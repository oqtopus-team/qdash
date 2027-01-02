import type { ExecutionGraphNode, ExecutionGraphResponse, TaskResultListItem } from "@/schemas";

/** One task result as the tests describe it; the graph and the list API are derived from these. */
export type TaskFixture = Partial<Omit<TaskResultListItem, "task_id">> & {
  task_id: string;
  task_name: string;
  upstream_id?: string;
};

const STATUS_PRECEDENCE = ["running", "failed", "scheduled", "cancelled", "completed", "pending"];

/** The ID of the graph node that counts a task. */
export const nodeIdOf = ({
  invocation,
  task_name,
}: Pick<TaskFixture, "invocation" | "task_name">) =>
  JSON.stringify(
    invocation
      ? ["call", invocation.step_id ?? null, invocation.call_id]
      : ["task", null, task_name],
  );

/** A node without tasks, with the given fields set. */
export function graphNode(
  fields: Partial<ExecutionGraphNode> & { task_name: string },
): ExecutionGraphNode {
  return {
    node_id: JSON.stringify(["task", null, fields.task_name]),
    label: fields.task_name,
    status: "completed",
    total: 0,
    completed: 0,
    running: 0,
    scheduled: 0,
    failed: 0,
    cancelled: 0,
    skipped: 0,
    warning_count: 0,
    qids: [],
    qid_count: 0,
    sample_qids: [],
    sample_task_ids: [],
    ...fields,
  };
}

/** The graph `GET /executions/{id}/graph?include_qids=false` returns for these tasks. */
export function graphOf(tasks: readonly TaskFixture[]): ExecutionGraphResponse {
  const groups = new Map<string, TaskFixture[]>();
  for (const task of tasks) {
    const nodeId = nodeIdOf(task);
    groups.set(nodeId, [...(groups.get(nodeId) ?? []), task]);
  }
  const nodeOfTask = new Map(tasks.map((task) => [task.task_id, nodeIdOf(task)]));
  const nodes = [...groups].map(([node_id, group]) => {
    const [{ task_name, invocation }] = group;
    const count = (status: string) => group.filter((task) => task.status === status).length;
    const qids = [...new Set(group.flatMap(({ qid }) => (qid ? [qid] : [])))].sort();
    const call_id = invocation?.call_id;
    return graphNode({
      node_id,
      label: call_id && call_id !== task_name ? `${task_name} (${call_id})` : task_name,
      task_name,
      call_id,
      step_id: invocation?.step_id,
      status: STATUS_PRECEDENCE.find((status) => count(status) > 0) ?? "skipped",
      total: group.length,
      completed: count("completed"),
      running: count("running"),
      scheduled: count("scheduled"),
      failed: count("failed"),
      cancelled: count("cancelled"),
      skipped: count("skipped"),
      warning_count: group.reduce((sum, { warnings }) => sum + (warnings?.length ?? 0), 0),
      qid_count: qids.length,
      sample_qids: qids.slice(0, 8),
    });
  });
  const edges = new Map<string, { source: string; target: string; count: number }>();
  for (const { upstream_id, task_id } of tasks) {
    const source = upstream_id && nodeOfTask.get(upstream_id);
    const target = nodeOfTask.get(task_id);
    if (!source || !target || source === target) continue;
    const key = `${source}->${target}`;
    edges.set(key, { source, target, count: (edges.get(key)?.count ?? 0) + 1 });
  }
  return {
    execution_id: "exec-1",
    total_tasks: tasks.length,
    aggregated: nodes.length < tasks.length,
    nodes,
    edges: [...edges.values()],
  };
}
