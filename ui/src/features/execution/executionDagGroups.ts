import type { TaskWarning } from "@/schemas";

/** One task run drawn in the execution graph. */
export interface ExecutionDagTask {
  task_id: string;
  name: string;
  status: string;
  upstream_id?: string;
  start_at?: string;
  elapsed_time?: string;
  figure_path?: string[];
  input_parameters?: Record<string, unknown>;
  output_parameters?: Record<string, unknown>;
  warnings?: TaskWarning[];
  /** Planned step and call this run executed; runs of one call share a group. */
  invocation?: { step_id?: string | null; call_id: string } | null;
  /**
   * The run's task (and call) name without its target, shared by every run of the call.
   * Labels its group, and groups older runs without an invocation; `name` when absent.
   */
  group_name?: string;
}

/** Every run of one planned call (or, for older results, of one task name). */
export interface ExecutionTaskGroup<T extends ExecutionDagTask = ExecutionDagTask> {
  key: string;
  label: string;
  stepId: string | null;
  tasks: T[];
  /** Rolled-up status of the whole group. */
  status: string;
  statusCounts: ReadonlyMap<string, number>;
  completed: number;
  failed: number;
  /** Runs that reported at least one quality warning. */
  withWarnings: number;
}

interface ExecutionTaskGroupEdge {
  id: string;
  source: string;
  target: string;
}

interface ExecutionTaskGrouping<T extends ExecutionDagTask = ExecutionDagTask> {
  /** Groups in the order their first run appears. */
  groups: ExecutionTaskGroup<T>[];
  /** Upstream relations between distinct groups, one edge per group pair. */
  edges: ExecutionTaskGroupEdge[];
  /** Whether any group holds more than one run, so grouping changes the graph. */
  hasRepeatedGroups: boolean;
}

// The status a group shows is the most urgent one among its runs.
const ROLL_UP_PRECEDENCE = ["running", "failed", "scheduled", "cancelled", "completed"] as const;

/** Status order for listing and filtering a group's runs. */
export const GROUP_STATUS_ORDER: readonly string[] = [...ROLL_UP_PRECEDENCE, "pending"];

/**
 * The status a group shows, as the execution graph API rolls it up: the first of
 * `GROUP_STATUS_ORDER` any run has, else the first other status in sorted order (an
 * all-skipped group is skipped), else pending.
 */
export function rollUpGroupStatus(statusCounts: ReadonlyMap<string, number>): string {
  for (const status of GROUP_STATUS_ORDER) {
    if (statusCounts.get(status)) return status;
  }
  const others = [...statusCounts.keys()].filter((status) => statusCounts.get(status)).sort();
  return others[0] ?? "pending";
}

function taskGroupKey(task: ExecutionDagTask): string {
  const invocation = task.invocation;
  if (invocation) {
    return `call:${JSON.stringify([invocation.step_id ?? null, invocation.call_id])}`;
  }
  return `name:${task.group_name ?? task.name}`;
}

/**
 * Groups task runs by planned call, keeping first-seen order, and collapses the upstream
 * relations between runs into one edge per pair of distinct groups.
 */
export function groupExecutionTasks<T extends ExecutionDagTask>(
  tasks: readonly T[],
): ExecutionTaskGrouping<T> {
  const byKey = new Map<string, { label: string; stepId: string | null; tasks: T[] }>();
  const groupKeyByTaskId = new Map<string, string>();

  for (const task of tasks) {
    const key = taskGroupKey(task);
    groupKeyByTaskId.set(task.task_id, key);
    const existing = byKey.get(key);
    if (existing) {
      existing.tasks.push(task);
    } else {
      byKey.set(key, {
        label: task.group_name ?? task.invocation?.call_id ?? task.name,
        stepId: task.invocation?.step_id ?? null,
        tasks: [task],
      });
    }
  }

  const groups: ExecutionTaskGroup<T>[] = [];
  let hasRepeatedGroups = false;
  for (const [key, entry] of byKey) {
    const statusCounts = new Map<string, number>();
    let withWarnings = 0;
    for (const task of entry.tasks) {
      statusCounts.set(task.status, (statusCounts.get(task.status) ?? 0) + 1);
      if (task.warnings?.length) withWarnings += 1;
    }
    if (entry.tasks.length > 1) hasRepeatedGroups = true;
    groups.push({
      key,
      label: entry.label,
      stepId: entry.stepId,
      tasks: entry.tasks,
      status: rollUpGroupStatus(statusCounts),
      statusCounts,
      completed: statusCounts.get("completed") ?? 0,
      failed: statusCounts.get("failed") ?? 0,
      withWarnings,
    });
  }

  const edges = new Map<string, ExecutionTaskGroupEdge>();
  for (const task of tasks) {
    if (!task.upstream_id) continue;
    const source = groupKeyByTaskId.get(task.upstream_id);
    const target = groupKeyByTaskId.get(task.task_id);
    if (source === undefined || target === undefined || source === target) continue;
    const id = `${source}->${target}`;
    if (!edges.has(id)) edges.set(id, { id, source, target });
  }

  return { groups, edges: [...edges.values()], hasRepeatedGroups };
}
