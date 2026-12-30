import { describe, expect, it } from "vite-plus/test";

import {
  groupExecutionTasks,
  rollUpGroupStatus,
  type ExecutionDagTask,
} from "@/features/execution/executionDagGroups";

function task(overrides: Partial<ExecutionDagTask> & { task_id: string }): ExecutionDagTask {
  return { name: "CheckT1", status: "completed", ...overrides };
}

describe("groupExecutionTasks", () => {
  it("groups by planned step and call in first-seen order, else by task name", () => {
    const { groups, hasRepeatedGroups } = groupExecutionTasks([
      task({ task_id: "a", name: "0-CheckT1", invocation: { step_id: "s2", call_id: "CheckT1" } }),
      task({ task_id: "b", name: "Legacy" }),
      task({ task_id: "c", name: "1-CheckT1", invocation: { step_id: "s2", call_id: "CheckT1" } }),
      // The same call in another step is another group.
      task({ task_id: "d", name: "0-CheckT1", invocation: { step_id: "s3", call_id: "CheckT1" } }),
      task({ task_id: "e", name: "Legacy" }),
      task({ task_id: "f", name: "0-CheckT1", invocation: { call_id: "CheckT1" } }),
    ]);

    expect(
      groups.map((group) => [group.label, group.stepId, group.tasks.map((t) => t.task_id)]),
    ).toEqual([
      ["CheckT1", "s2", ["a", "c"]],
      ["Legacy", null, ["b", "e"]],
      ["CheckT1", "s3", ["d"]],
      ["CheckT1", null, ["f"]],
    ]);
    expect(new Set(groups.map((group) => group.key)).size).toBe(4);
    expect(hasRepeatedGroups).toBe(true);
  });

  it("groups older runs by their target-free name and labels groups with it", () => {
    const { groups } = groupExecutionTasks([
      task({ task_id: "a", name: "0-CheckT1", group_name: "CheckT1" }),
      task({ task_id: "b", name: "1-CheckT1", group_name: "CheckT1" }),
      task({
        task_id: "c",
        name: "0-CheckRabi (fine)",
        group_name: "CheckRabi (fine)",
        invocation: { step_id: "s1", call_id: "fine" },
      }),
    ]);

    expect(groups.map((group) => [group.label, group.tasks.map((t) => t.task_id)])).toEqual([
      ["CheckT1", ["a", "b"]],
      ["CheckRabi (fine)", ["c"]],
    ]);
  });

  it("reports no repeated groups when every task is its own group", () => {
    const { groups, hasRepeatedGroups } = groupExecutionTasks([
      task({ task_id: "a", name: "CheckT1" }),
      task({ task_id: "b", name: "CheckT2" }),
    ]);

    expect(groups).toHaveLength(2);
    expect(hasRepeatedGroups).toBe(false);
  });

  it("collapses run edges into one edge per pair of distinct groups", () => {
    const { groups, edges } = groupExecutionTasks([
      task({ task_id: "r0", name: "Rabi" }),
      task({ task_id: "r1", name: "Rabi", upstream_id: "r0" }),
      task({ task_id: "t0", name: "T1", upstream_id: "r0" }),
      task({ task_id: "t1", name: "T1", upstream_id: "r1" }),
      task({ task_id: "x", name: "T2", upstream_id: "missing" }),
    ]);

    const [rabi, t1] = groups;
    expect(edges).toEqual([{ id: `${rabi.key}->${t1.key}`, source: rabi.key, target: t1.key }]);
  });

  it("counts completed, failed, and warned runs and rolls up the group status", () => {
    const [group] = groupExecutionTasks([
      task({ task_id: "a", status: "completed" }),
      task({ task_id: "b", status: "failed" }),
      task({ task_id: "c", status: "completed", warnings: [{ code: "w", message: "m" }] }),
    ]).groups;

    expect(group).toMatchObject({ status: "failed", completed: 2, failed: 1, withWarnings: 1 });
    expect(group.statusCounts.get("completed")).toBe(2);
  });
});

describe("rollUpGroupStatus", () => {
  const rollUp = (...statuses: string[]) =>
    rollUpGroupStatus(
      statuses.reduce(
        (counts, status) => counts.set(status, (counts.get(status) ?? 0) + 1),
        new Map<string, number>(),
      ),
    );

  it("ranks running over failed over scheduled over cancelled over completed over pending", () => {
    expect(rollUp("completed", "failed", "running")).toBe("running");
    expect(rollUp("completed", "scheduled", "failed")).toBe("failed");
    expect(rollUp("cancelled", "scheduled")).toBe("scheduled");
    expect(rollUp("completed", "cancelled")).toBe("cancelled");
    expect(rollUp("pending", "completed")).toBe("completed");
    expect(rollUp("pending", "unknown")).toBe("pending");
  });

  it("rolls an all-skipped group up to skipped, as the API does", () => {
    expect(rollUp("skipped", "skipped")).toBe("skipped");
    expect(rollUp("skipped", "aborted")).toBe("aborted");
    expect(rollUp("skipped", "pending")).toBe("pending");
  });
});
