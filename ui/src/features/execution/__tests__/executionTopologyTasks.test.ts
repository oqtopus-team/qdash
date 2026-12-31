import { describe, expect, it } from "vite-plus/test";

import type { Task } from "@/schemas";

import {
  buildTaskOccurrences,
  distinctCallId,
  entityQids,
  filterTaskGroupsByOccurrence,
  groupTasksByEntity,
  nodeOccurrenceOptions,
  taskRowOf,
  taskRunLabels,
} from "@/features/execution/executionTopologyTasks";
import { detailTaskId } from "@/lib/utils/chipTaskRow";

import { graphNode } from "./executionGraphFixture";

function task(name: string, qid: string, invocation?: Task["invocation"]): Task {
  return { name, qid, task_id: `${name}-${qid}`, invocation };
}

function labels(entries: Task[], mode: "1q" | "2q" = "1q"): string[] {
  return buildTaskOccurrences(entries, mode).options.map((option) => option.label);
}

function keyOf(entries: Task[], mode: "1q" | "2q", label: string): string {
  const option = buildTaskOccurrences(entries, mode).options.find(
    (candidate) => candidate.label === label,
  );
  if (!option) throw new Error(`no occurrence labelled ${label}`);
  return option.key;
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

describe("buildTaskOccurrences", () => {
  it("lists each task once, in workflow order, when it never repeats", () => {
    expect(labels(tasks)).toEqual(["CheckStatus", "CheckRabi", "CreateHPIPulse"]);
    expect(labels(tasks, "2q")).toEqual(["CheckCrossResonance", "CheckStatus"]);
  });

  it("skips tasks without a qid or name", () => {
    expect(labels([{ name: "CheckRabi" }, { qid: "0" }, task("CheckT1", "0")])).toEqual([
      "CheckT1",
    ]);
  });

  it("numbers a task that runs again on the same qubit without a planned call", () => {
    const runs = [task("CheckT1", "0"), task("CheckRabi", "0"), task("CheckT1", "0")];

    expect(labels(runs)).toEqual(["CheckT1 (#1)", "CheckRabi", "CheckT1 (#2)"]);
    const { keyByTask } = buildTaskOccurrences(runs, "1q");
    expect(keyByTask.get(runs[0])).not.toBe(keyByTask.get(runs[2]));
  });

  it("names a single call by its call id when it differs from the task name", () => {
    expect(
      labels([task("CheckRamsey", "0", { step_id: "ramsey", call_id: "ramsey_fine" })]),
    ).toEqual(["CheckRamsey (ramsey_fine)"]);
  });

  it("tells repeated calls apart by call id", () => {
    const runs = [
      task("CheckRamsey", "0", { step_id: "ramsey", call_id: "ramsey_coarse" }),
      task("CheckRamsey", "0", { step_id: "ramsey", call_id: "ramsey_fine" }),
    ];

    expect(labels(runs)).toEqual(["CheckRamsey (ramsey_coarse)", "CheckRamsey (ramsey_fine)"]);
  });

  it("tells repeated runs apart by step id when the call id is the task name", () => {
    const runs = [
      task("CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
      task("CheckRabi", "0", { step_id: "calibrate", call_id: "CheckRabi" }),
      task("CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
    ];

    expect(labels(runs)).toEqual(["CheckT1 (pre_check)", "CheckRabi", "CheckT1 (post_check)"]);
  });

  it("joins step and call ids when both are needed", () => {
    const runs = [
      task("CheckRamsey", "0", { step_id: "step1", call_id: "ramsey_coarse" }),
      task("CheckRamsey", "0", { step_id: "step1", call_id: "ramsey_fine" }),
      task("CheckRamsey", "0", { step_id: "step2", call_id: "ramsey_coarse" }),
    ];

    expect(labels(runs)).toEqual([
      "CheckRamsey (step1.ramsey_coarse)",
      "CheckRamsey (step1.ramsey_fine)",
      "CheckRamsey (step2.ramsey_coarse)",
    ]);
  });

  it("numbers the same planned call repeated on one target", () => {
    const runs = [
      task("CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
      task("CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
      task("CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
    ];

    expect(labels(runs)).toEqual([
      "CheckT1 (pre_check #1)",
      "CheckT1 (pre_check #2)",
      "CheckT1 (post_check)",
    ]);
  });

  it("shares one occurrence across qubits that each ran the task once", () => {
    const runs = [task("CheckT1", "0"), task("CheckT1", "1"), task("CheckT1", "0")];
    const { options, keyByTask } = buildTaskOccurrences(runs, "1q");

    expect(options.map((option) => option.label)).toEqual(["CheckT1 (#1)", "CheckT1 (#2)"]);
    expect(keyByTask.get(runs[0])).toBe(keyByTask.get(runs[1]));
  });

  it("counts both directions of a coupling in one pass as one occurrence", () => {
    const runs = [
      task("CheckCrossResonance", "0-1"),
      task("CheckCrossResonance", "1-0"),
      task("CheckCrossResonance", "0-1"),
    ];
    const { options, keyByTask } = buildTaskOccurrences(runs, "2q");

    expect(options.map((option) => option.label)).toEqual([
      "CheckCrossResonance (#1)",
      "CheckCrossResonance (#2)",
    ]);
    expect(keyByTask.get(runs[0])).toBe(keyByTask.get(runs[1]));
    expect(keyByTask.get(runs[2])).toBe(options[1].key);
  });

  it("keeps the two topology modes apart", () => {
    const runs = [task("CheckStatus", "0"), task("CheckStatus", "0-1")];

    expect(buildTaskOccurrences(runs, "1q").keyByTask.has(runs[1])).toBe(false);
    expect(buildTaskOccurrences(runs, "2q").keyByTask.has(runs[0])).toBe(false);
  });
});

describe("filterTaskGroupsByOccurrence", () => {
  it("keeps only the entities that ran the selected task", () => {
    const { oneQubit } = groupTasksByEntity(tasks);
    const { keyByTask } = buildTaskOccurrences(tasks, "1q");
    const filtered = filterTaskGroupsByOccurrence(
      oneQubit,
      keyByTask,
      keyOf(tasks, "1q", "CreateHPIPulse"),
    );

    expect(Object.keys(filtered)).toEqual(["0"]);
    expect(filtered["0"]).toHaveLength(1);
  });

  it("keeps only the targets that reached a later occurrence", () => {
    const runs = [task("CheckT1", "0"), task("CheckT1", "1"), task("CheckT1", "0")];
    const { oneQubit } = groupTasksByEntity(runs);
    const { keyByTask } = buildTaskOccurrences(runs, "1q");
    const second = filterTaskGroupsByOccurrence(
      oneQubit,
      keyByTask,
      keyOf(runs, "1q", "CheckT1 (#2)"),
    );

    expect(Object.keys(second)).toEqual(["0"]);
    expect(second["0"]).toEqual([runs[2]]);
  });

  it("returns nothing when no task is selected", () => {
    const { oneQubit } = groupTasksByEntity(tasks);
    const { keyByTask } = buildTaskOccurrences(tasks, "1q");

    expect(filterTaskGroupsByOccurrence(oneQubit, keyByTask, "")).toEqual({});
  });
});

describe("nodeOccurrenceOptions", () => {
  const node = (task_name: string, qids: string[], step_id?: string, call_id?: string) =>
    graphNode({
      node_id: JSON.stringify([step_id, call_id, task_name]),
      task_name,
      step_id,
      call_id,
      sample_qids: qids,
    });

  it("lists the nodes of one topology mode in workflow order", () => {
    const nodes = [
      node("CheckT1", ["0", "1"]),
      node("CheckCrossResonance", ["0-1"]),
      node("Configure", []),
      node("CheckRabi", ["Q00"]),
    ];

    expect(nodeOccurrenceOptions(nodes, "1q").map(({ label }) => label)).toEqual([
      "CheckT1",
      "CheckRabi",
    ]);
    expect(nodeOccurrenceOptions(nodes, "2q")).toEqual([
      { key: nodes[1].node_id, label: "CheckCrossResonance" },
    ]);
  });

  it("tells nodes of one task name apart by step and call", () => {
    const labels = (nodes: ReturnType<typeof node>[]) =>
      nodeOccurrenceOptions(nodes, "1q").map(({ label }) => label);

    expect(
      labels([node("CheckT1", ["0"], "pre", "CheckT1"), node("CheckT1", ["0"], "post", "CheckT1")]),
    ).toEqual(["CheckT1 (pre)", "CheckT1 (post)"]);
    expect(labels([node("CheckRamsey", ["0"], "ramsey", "fine")])).toEqual(["CheckRamsey (fine)"]);
  });
});

describe("entityQids", () => {
  it("names every recorded form of a target, and both directions of a coupling", () => {
    expect(entityQids([task("CheckT1", "Q00"), task("CheckRabi", "0")])).toEqual(["0", "Q00"]);
    expect(entityQids([task("CheckCrossResonance", "0-1")])).toEqual(["0-1", "1-0"]);
    expect(entityQids([])).toEqual([]);
  });
});

describe("taskRowOf", () => {
  it("marks a list item as a summary even without a figure count", () => {
    const row = taskRowOf({
      task_id: "t1",
      task_name: "CheckT1",
      qid: "0",
      chip_id: "64Q",
      status: "completed",
      execution_id: "exec-1",
    });

    expect(row).toMatchObject({ name: "CheckT1", figure_count: 0 });
    expect(detailTaskId(row)).toBe("t1");
  });
});

describe("taskRunLabels", () => {
  function runLabels(runs: Task[]): (string | null)[] {
    const labelsByTask = taskRunLabels(runs);
    return runs.map((run) => labelsByTask.get(run) ?? null);
  }

  it("names a repeated run by its step when its call id is the task name", () => {
    expect(
      runLabels([
        task("CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
        task("CheckRabi", "0", { step_id: "calibrate", call_id: "CheckRabi" }),
        task("CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
      ]),
    ).toEqual(["pre_check", null, "post_check"]);
  });

  it("keeps a distinct call id, and the step it ran in when steps differ", () => {
    expect(
      runLabels([task("CheckRamsey", "0", { step_id: "ramsey", call_id: "ramsey_fine" })]),
    ).toEqual(["ramsey_fine"]);
    expect(
      runLabels([
        task("CheckRamsey", "0", { step_id: "step1", call_id: "ramsey_fine" }),
        task("CheckRamsey", "0", { step_id: "step2", call_id: "ramsey_fine" }),
      ]),
    ).toEqual(["step1.ramsey_fine", "step2.ramsey_fine"]);
  });

  it("numbers the same planned call repeated on the target", () => {
    expect(
      runLabels([
        task("CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
        task("CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
        task("CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
      ]),
    ).toEqual(["pre_check #1", "pre_check #2", "post_check"]);
  });

  it("numbers repeated runs recorded without a planned call", () => {
    expect(runLabels([task("CheckT1", "0"), task("CheckRabi", "0"), task("CheckT1", "0")])).toEqual(
      ["#1", null, "#2"],
    );
  });

  it("matches the topology filter for both directions of a coupling", () => {
    expect(
      runLabels([
        task("CheckCrossResonance", "0-1"),
        task("CheckCrossResonance", "1-0"),
        task("CheckCrossResonance", "0-1"),
      ]),
    ).toEqual(["#1", "#1", "#2"]);
  });
});

describe("buildTaskOccurrences edge cases", () => {
  it("counts padded and plain ids of one qubit as the same target", () => {
    const runs = [task("CheckT1", "Q00"), task("CheckT1", "0")];
    const { keyByTask } = buildTaskOccurrences(runs, "1q");

    expect(labels(runs)).toEqual(["CheckT1 (#1)", "CheckT1 (#2)"]);
    expect(keyByTask.get(runs[0])).not.toBe(keyByTask.get(runs[1]));
  });

  it("skips malformed coupling ids", () => {
    const runs = [
      task("CheckCrossResonance", "0-"),
      task("CheckCrossResonance", "-1"),
      task("CheckCrossResonance", "0-1"),
    ];
    const { options, keyByTask } = buildTaskOccurrences(runs, "2q");

    expect(options.map((option) => option.label)).toEqual(["CheckCrossResonance"]);
    expect(keyByTask.has(runs[0])).toBe(false);
    expect(keyByTask.has(runs[1])).toBe(false);
    expect(labels(runs, "1q")).toEqual([]);
  });

  it("tells a run with a planned call apart from one recorded without", () => {
    const runs = [
      task("CheckT1", "0"),
      task("CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
      task("CheckRamsey", "0"),
      task("CheckRamsey", "0", { step_id: "ramsey", call_id: "ramsey_fine" }),
    ];

    expect(labels(runs)).toEqual([
      "CheckT1",
      "CheckT1 (post_check)",
      "CheckRamsey",
      "CheckRamsey (ramsey.ramsey_fine)",
    ]);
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
