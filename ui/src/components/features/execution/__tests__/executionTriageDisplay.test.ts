import { describe, expect, it } from "vitest";

import type { ExecutionTriageResponse } from "@/schemas";

import {
  anyExecutionTriageActive,
  executionTriageScopeLabel,
  executionTriageSummaryPreview,
  latestScopedTriage,
} from "../executionTriageDisplay";

const base: ExecutionTriageResponse = {
  evaluation_id: "etr_1",
  project_id: "lab-a",
  execution_id: "exec-1",
  chip_id: "64Q",
  triggered_by: "owner",
  requested_at: "2026-12-07T09:00:00Z",
};

describe("executionTriageSummaryPreview", () => {
  it("previews the first finding row of the summary table", () => {
    const summary = [
      "## Triage Summary",
      "",
      "| Qubit | Classification | Evidence | Next step |",
      "| --- | --- | --- | --- |",
      "| 12 | REANALYZED | spec-12 | Confirm on hardware |",
    ].join("\n");

    expect(executionTriageSummaryPreview(summary)).toBe(
      "12 · REANALYZED · spec-12 · Confirm on hardware",
    );
  });

  it("previews plain text as it is, and nothing for no summary", () => {
    expect(executionTriageSummaryPreview("Nothing to diagnose.")).toBe("Nothing to diagnose.");
    expect(executionTriageSummaryPreview(null)).toBeNull();
    expect(executionTriageSummaryPreview("## Triage Summary\n")).toBeNull();
  });
});

describe("executionTriageScopeLabel", () => {
  it("names the narrowest scope", () => {
    expect(executionTriageScopeLabel(base)).toBe("Whole execution");
    expect(executionTriageScopeLabel({ ...base, qid: "12" })).toBe("Qubit 12");
    expect(executionTriageScopeLabel({ ...base, qid: "12", task_id: "t1" })).toBe("Task t1");
  });
});

describe("latestScopedTriage", () => {
  it("finds the newest diagnosis of exactly one qubit and task result", () => {
    const whole = { ...base, evaluation_id: "etr_whole" };
    const qubit = { ...base, evaluation_id: "etr_qubit", qid: "12" };
    const task = { ...base, evaluation_id: "etr_task", qid: "12", task_id: "t1" };
    const data = { execution_id: "exec-1", latest: whole, evaluations: [whole, qubit, task] };

    expect(latestScopedTriage(data, "12", "t1")?.evaluation_id).toBe("etr_task");
    expect(latestScopedTriage(data, "12", "t2")).toBeNull();
    expect(latestScopedTriage(undefined, "12", "t1")).toBeNull();
  });
});

describe("anyExecutionTriageActive", () => {
  it("keeps polling a running whole-execution diagnosis behind many settled scoped ones", () => {
    const latest = { ...base, evaluation_id: "etr_whole", status: "running" as const };
    const scoped = Array.from({ length: 50 }, (_, index) => ({
      ...base,
      evaluation_id: `etr_task_${index}`,
      qid: "12",
      task_id: `t${index}`,
      status: "completed" as const,
    }));

    expect(anyExecutionTriageActive({ execution_id: "exec-1", latest, evaluations: scoped })).toBe(
      true,
    );
    expect(
      anyExecutionTriageActive({
        execution_id: "exec-1",
        latest: { ...latest, status: "completed" },
        evaluations: scoped,
      }),
    ).toBe(false);
    expect(anyExecutionTriageActive(undefined)).toBe(false);
  });
});
