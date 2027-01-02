import { describe, expect, it } from "vite-plus/test";

import {
  readTargetPlans,
  targetPlanEntities,
  targetPlanOfStep,
} from "@/features/execution/executionTargetPlan";

const note = {
  target_plan: {
    cr: {
      selected_targets: ["0-1", "2-3"],
      excluded: [
        { target: "1-0", reason: "wrong direction" },
        { target: "4-5", reason: "low fidelity" },
        { target: "6-7", reason: "low fidelity" },
        { target: "8-9" },
        { reason: "names no target" },
      ],
      ordering_groups: [["0-1"], ["2-3"]],
      batch_hints: { "0-1": "mux-0", "2-3": "mux-0", "4-5": "mux-1" },
      metadata: {
        planner_name: "cr_fidelity",
        direction: "forward",
        fast_pairs: 0,
        inverse: false,
        standalone_qids: ["1", "2"],
        limits: { t1: 1 },
        threshold: null,
      },
    },
  },
};

describe("readTargetPlans", () => {
  it("reads the targets, reasons, order and settings of a step", () => {
    expect(readTargetPlans(note)).toEqual([
      {
        stepKey: "cr",
        planner: "cr_fidelity",
        directionality: "forward",
        selected: ["0-1", "2-3"],
        excluded: [
          { reason: "low fidelity", targets: ["4-5", "6-7"] },
          { reason: "wrong direction", targets: ["1-0"] },
          { reason: "No reason recorded", targets: ["8-9"] },
        ],
        excludedCount: 4,
        orderingGroupCount: 2,
        batchHints: [
          ["mux-0", 2],
          ["mux-1", 1],
        ],
        metadata: [
          ["fast_pairs", "0"],
          ["inverse", "false"],
          ["standalone_qids", "2 items"],
          ["limits", "1 entry"],
        ],
      },
    ]);
  });

  it("keeps what the engine did not record unknown", () => {
    const [plan] = readTargetPlans({
      target_plan: { one: { selected_targets: ["0"], ordering_groups: null } },
    });

    expect(plan).toMatchObject({ planner: null, orderingGroupCount: null, batchHints: null });
  });

  it("sorts selected and excluded targets in numeric order", () => {
    const [plan] = readTargetPlans({
      target_plan: {
        one: {
          selected_targets: ["10", "2", "1", "100", "0"],
          excluded: [
            { target: "12", reason: "dropped" },
            { target: "3", reason: "dropped" },
          ],
        },
      },
    });

    expect(plan.selected).toEqual(["0", "1", "2", "10", "100"]);
    expect(plan.excluded[0].targets).toEqual(["3", "12"]);
  });

  it.each([
    ["no note", null],
    ["a V1 note", { flow_run_id: "run" }],
    ["a plan that is a list", { target_plan: ["0"] }],
    ["a step without targets", { target_plan: { one: { excluded: [] }, two: "0" } }],
  ])("reads nothing from %s", (_, value) => {
    expect(readTargetPlans(value)).toEqual([]);
  });
});

describe("targetPlanOfStep", () => {
  const [only] = readTargetPlans(note);
  const other = { ...only, stepKey: "other" };

  it("finds the plan by step", () => {
    expect(targetPlanOfStep([other, only], "cr")).toBe(only);
    expect(targetPlanOfStep([only], "another-step")).toBeNull();
  });

  it("uses the only plan for a call without a step, and none of several", () => {
    expect(targetPlanOfStep([only], null)).toBe(only);
    expect(targetPlanOfStep([only, other], undefined)).toBeNull();
  });
});

describe("targetPlanEntities", () => {
  const [plan] = readTargetPlans(note);

  it("joins both directions of a coupling and keeps which one was left out", () => {
    const entities = targetPlanEntities(plan, "2q")!;

    expect([...entities.selected]).toEqual(["0-1", "2-3"]);
    expect(entities.excluded.get("0-1")).toEqual([{ target: "1-0", reason: "wrong direction" }]);
  });

  it("is null for a mode the plan names no target of", () => {
    expect(targetPlanEntities(plan, "1q")).toBeNull();
  });
});
