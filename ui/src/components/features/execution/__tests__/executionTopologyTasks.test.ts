import { describe, expect, it } from "vitest";

import type { Task } from "@/schemas";

import {
  distinctCallId,
  filterTaskGroupsByName,
  groupTasksByEntity,
  resolveInitialTaskIndex,
  taskDetailTarget,
} from "@/components/features/execution/executionTopologyTasks";

function task(name: string, qid: string): Task {
  return { name, qid, task_id: `${name}-${qid}` };
}

const tasks: Task[] = [
  task("CheckStatus", "Q00"),
  task("CheckRabi", "Q00"),
  task("CreateHPIPulse", "Q00"),
  task("CheckRabi", "1"),
  task("CheckCrossResonance", "2-1"),
  task("CheckStatus", "1-2"),
];

describe("groupTasksByEntity", () => {
  it("keeps every task of a qubit in execution order", () => {
    const { oneQubit } = groupTasksByEntity(tasks);

    expect(oneQubit["0"].map((entry) => entry.name)).toEqual([
      "CheckStatus",
      "CheckRabi",
      "CreateHPIPulse",
    ]);
    expect(oneQubit["1"].map((entry) => entry.name)).toEqual(["CheckRabi"]);
  });

  it("normalizes coupling ids so both directions share one group", () => {
    const { coupling } = groupTasksByEntity(tasks);

    expect(Object.keys(coupling)).toEqual(["1-2"]);
    expect(coupling["1-2"].map((entry) => entry.name)).toEqual([
      "CheckCrossResonance",
      "CheckStatus",
    ]);
  });
});

describe("filterTaskGroupsByName", () => {
  it("keeps only the entities that ran the selected task", () => {
    const { oneQubit } = groupTasksByEntity(tasks);
    const filtered = filterTaskGroupsByName(oneQubit, "CreateHPIPulse");

    expect(Object.keys(filtered)).toEqual(["0"]);
    expect(filtered["0"]).toHaveLength(1);
  });

  it("returns nothing when no task is selected", () => {
    const { oneQubit } = groupTasksByEntity(tasks);

    expect(filterTaskGroupsByName(oneQubit, "")).toEqual({});
  });
});

describe("resolveInitialTaskIndex", () => {
  it("points at the task selected in the filter", () => {
    const { oneQubit } = groupTasksByEntity(tasks);

    expect(resolveInitialTaskIndex(oneQubit["0"], "CheckRabi")).toBe(1);
  });

  it("falls back to the first task when the name is absent", () => {
    const { oneQubit } = groupTasksByEntity(tasks);

    expect(resolveInitialTaskIndex(oneQubit["0"], "CheckT1")).toBe(0);
    expect(resolveInitialTaskIndex(oneQubit["0"], "")).toBe(0);
  });
});

describe("distinctCallId", () => {
  it("names the call only when it differs from the task", () => {
    expect(distinctCallId({ name: "CheckRamsey", invocation: { call_id: "ramsey_fine" } })).toBe(
      "ramsey_fine",
    );
    expect(distinctCallId({ name: "CheckRamsey", invocation: { call_id: "CheckRamsey" } })).toBe(
      null,
    );
    // Results recorded before task calls existed have no invocation.
    expect(distinctCallId({ name: "CheckRamsey" })).toBe(null);
  });
});

describe("taskDetailTarget", () => {
  it("finds the entity and position of a task result, as the grid groups it", () => {
    const tasks: Task[] = [
      { ...task("CheckRabi", "Q12"), task_id: "rabi-12" },
      { ...task("CheckT1", "12"), task_id: "t1-12" },
      { ...task("CheckCR", "13-12"), task_id: "cr-12-13" },
    ];

    expect(taskDetailTarget(tasks, "t1-12")).toEqual({
      entityId: "12",
      tasks: [tasks[0], tasks[1]],
      index: 1,
    });
    expect(taskDetailTarget(tasks, "cr-12-13")).toMatchObject({ entityId: "12-13", index: 0 });
    expect(taskDetailTarget(tasks, "missing")).toBeNull();
  });
});
