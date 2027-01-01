import type { ExecutionGraphNode } from "@/schemas";

import { isExecutionTerminal } from "@/lib/executionStatus";

interface ActivityTask {
  name?: string | null;
  qid?: string | null;
  status?: string | null;
}

/** Ended tasks by how they ended. */
interface TaskOutcomeCounts {
  completed: number;
  failed: number;
  cancelled: number;
  skipped: number;
}

/** How far an execution has got, as `ExecutionRunSummary` tells it. */
export interface ExecutionRunActivity {
  /** Tasks that completed, failed, or were cancelled. */
  done: number;
  outcomes: TaskOutcomeCounts;
  /** Tasks running now, of any name. They are not workers: one worker can measure many at once. */
  active: number;
  /** The first running task, or null while none runs. */
  current: {
    name: string;
    /** Runs of this task now. */
    running: number;
    /** The targets it measures now, or none when the source does not tell which they are. */
    targets: readonly string[];
  } | null;
  /** Other task names that run beside `current`. */
  otherTasks: number;
}

/** The activity read from every task result of the execution. */
export function taskRunActivity(tasks: readonly ActivityTask[]): ExecutionRunActivity {
  const running = tasks.filter((task) => task.status === "running");
  const first = running[0];
  const sameName = running.filter((task) => task.name === first?.name);
  const targets = sameName.flatMap((task) => (task.qid ? [task.qid] : []));
  const count = (status: string) => tasks.filter((task) => task.status === status).length;
  return {
    done: tasks.filter((task) => isExecutionTerminal(task.status)).length,
    outcomes: {
      completed: count("completed"),
      failed: count("failed"),
      cancelled: count("cancelled"),
      skipped: count("skipped"),
    },
    active: running.length,
    current: first
      ? { name: first.name || "a task", running: targets.length || sameName.length, targets }
      : null,
    otherTasks: new Set(
      running.filter((task) => task.name !== first?.name).map((task) => task.name || "a task"),
    ).size,
  };
}

/**
 * The activity read from the execution graph. A node samples its targets but does not say which of
 * them run now, so they are named only while all of its tasks run.
 */
export function graphRunActivity(nodes: readonly ExecutionGraphNode[]): ExecutionRunActivity {
  const running = nodes.filter((node) => node.running > 0);
  const first = running[0];
  const sameName = running.filter((node) => node.task_name === first?.task_name);
  const count = (of: (node: ExecutionGraphNode) => number, among = nodes) =>
    among.reduce((sum, node) => sum + of(node), 0);
  return {
    done: count((node) => node.completed + node.failed + node.cancelled),
    outcomes: {
      completed: count((node) => node.completed),
      failed: count((node) => node.failed),
      cancelled: count((node) => node.cancelled),
      skipped: count((node) => node.skipped ?? 0),
    },
    active: count((node) => node.running),
    current: first
      ? {
          name: first.task_name || "a task",
          running: count((node) => node.running, sameName),
          targets: sameName.every((node) => node.running === node.total)
            ? [...new Set(sameName.flatMap((node) => node.sample_qids ?? []))]
            : [],
        }
      : null,
    otherTasks: new Set(
      running.filter((node) => node.task_name !== first?.task_name).map((node) => node.task_name),
    ).size,
  };
}
