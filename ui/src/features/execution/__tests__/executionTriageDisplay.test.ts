import { describe, expect, it } from "vite-plus/test";

import type { ExecutionTriageResponse } from "@/schemas";

import {
  anyExecutionTriageActive,
  diagnosisTokensLabel,
  diagnosisUsageDetail,
  executionTriageScopeLabel,
  executionTriageSummaryPreview,
  formatCostUsd,
  formatDiagnosisDuration,
  formatTokenCount,
  knowledgeHref,
  latestScopedTriage,
  provenanceLabel,
  qubitPageHref,
  taskResultHref,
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

describe("provenanceLabel", () => {
  it("names the recorded choice, and nothing when none was recorded", () => {
    expect(provenanceLabel({ ...base, include_provenance: true })).toBe("Provenance: On");
    expect(provenanceLabel({ ...base, include_provenance: false })).toBe("Provenance: Off");
    expect(provenanceLabel({ ...base, include_provenance: null })).toBeNull();
    expect(provenanceLabel(base)).toBeNull();
  });
});

describe("formatDiagnosisDuration", () => {
  it.each([
    [850, "850ms"],
    [24_300, "24.3s"],
    [59_940, "59.9s"],
    [72_400, "1m 12s"],
    [3_900_000, "1h 5m"],
  ])("shows %i ms as %s", (ms, label) => {
    expect(formatDiagnosisDuration(ms)).toBe(label);
  });

  it("shows nothing for an unrecorded duration", () => {
    expect(formatDiagnosisDuration(null)).toBeNull();
    expect(formatDiagnosisDuration(undefined)).toBeNull();
  });
});

describe("token and cost formatting", () => {
  it("abbreviates token counts", () => {
    expect(formatTokenCount(950)).toBe("950");
    expect(formatTokenCount(18_400)).toBe("18.4k");
    expect(formatTokenCount(20_000)).toBe("20k");
    expect(formatTokenCount(1_230_000)).toBe("1.2M");
  });

  it("keeps a cheap turn's cost visible", () => {
    expect(formatCostUsd(0.0042)).toBe("$0.0042");
    expect(formatCostUsd(1.5)).toBe("$1.50");
  });

  it("summarizes a turn's usage and details it by kind", () => {
    const usage = { input_tokens: 12_000, output_tokens: 2_400, total_tokens: 14_400 };
    expect(diagnosisTokensLabel(usage)).toBe("14.4k tokens");
    expect(diagnosisUsageDetail(usage)).toBe("Input: 12,000\nOutput: 2,400\nTotal: 14,400");
    expect(
      diagnosisUsageDetail({
        ...usage,
        cache_read_tokens: 4_000,
        cache_write_tokens: 500,
        total_tokens: 18_900,
        cost_usd: 0.0815,
      }),
    ).toBe(
      "Input: 16,500 (12,000 uncached, 4,000 cache read, 500 cache write)\nOutput: 2,400\nTotal: 18,900\nCost: $0.08",
    );
  });

  it("shows the total input when most of it was read from the cache", () => {
    // A Pi turn as reported: input_tokens counts only the uncached part.
    const detail = diagnosisUsageDetail({
      input_tokens: 30,
      output_tokens: 2_727,
      cache_read_tokens: 287_501,
      cache_write_tokens: 39_448,
      total_tokens: 329_706,
    });
    expect(detail.split("\n")[0]).toBe(
      "Input: 326,979 (30 uncached, 287,501 cache read, 39,448 cache write)",
    );
    expect(
      diagnosisUsageDetail({
        input_tokens: 100,
        output_tokens: 5,
        cache_read_tokens: 900,
        total_tokens: 1_005,
      }).split("\n")[0],
    ).toBe("Input: 1,000 (100 uncached, 900 cache read)");
  });
});

describe("diagnosis links", () => {
  it("links task results, task knowledge, and qubits but not couplings", () => {
    expect(taskResultHref("map/12")).toBe("/task-results/map%2F12");
    expect(knowledgeHref("CheckRabi")).toBe("/knowledge/CheckRabi");
    expect(qubitPageHref("144Qv2", "46")).toBe("/chip/144Qv2/qubit/46");
    expect(qubitPageHref("144Qv2", "12-13")).toBeNull();
  });
});
