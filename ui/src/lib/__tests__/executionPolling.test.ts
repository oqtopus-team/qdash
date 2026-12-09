import { describe, expect, it } from "vite-plus/test";

import {
  executionDetailPollInterval,
  executionListPollInterval,
  groupedExecutionStatuses,
  lockStatusPollInterval,
} from "@/lib/executionPolling";
import type { ExecutionGroupItem, ExecutionResponseSummary } from "@/schemas";

function execution(status: string): ExecutionResponseSummary {
  return {
    name: `flow-${status}`,
    execution_id: `exec-${status}`,
    status,
    start_at: "2026-01-01T00:00:00Z",
    end_at: null,
    elapsed_time: null,
    tags: [],
    note: {},
  };
}

describe("executionListPollInterval", () => {
  it("polls fast while any execution is in flight", () => {
    expect(executionListPollInterval(["completed", "running"])).toBe(5_000);
    expect(executionListPollInterval(["cancelling"])).toBe(5_000);
  });

  it("polls slowly when every execution has settled", () => {
    expect(executionListPollInterval(["completed", "failed", undefined])).toBe(30_000);
    expect(executionListPollInterval([])).toBe(30_000);
  });
});

describe("executionDetailPollInterval", () => {
  it("stops once the execution is terminal", () => {
    expect(executionDetailPollInterval("completed")).toBe(false);
    expect(executionDetailPollInterval("cancelled")).toBe(false);
  });

  it("polls while the execution is in flight or not yet read", () => {
    expect(executionDetailPollInterval("running")).toBe(5_000);
    expect(executionDetailPollInterval(undefined)).toBe(5_000);
  });
});

describe("lockStatusPollInterval", () => {
  it("polls fast only while the lock is held", () => {
    expect(lockStatusPollInterval(true)).toBe(3_000);
    expect(lockStatusPollInterval(false)).toBe(15_000);
    expect(lockStatusPollInterval(undefined)).toBe(15_000);
  });
});

describe("groupedExecutionStatuses", () => {
  it("reads executions of every row kind, collapsed children included", () => {
    const items: ExecutionGroupItem[] = [
      { kind: "execution", execution: execution("completed") },
      {
        kind: "agent_session",
        children: [
          {
            action_id: "a-1",
            sequence: 1,
            attempt: 1,
            execution: execution("running"),
          } as NonNullable<ExecutionGroupItem["children"]>[number],
        ],
      },
      {
        kind: "calibration_session",
        pipeline_runs: [
          { executions: [execution("scheduled")] } as NonNullable<
            ExecutionGroupItem["pipeline_runs"]
          >[number],
        ],
        nested_agent_sessions: [
          {
            children: [{ execution: execution("failed") }],
          } as NonNullable<ExecutionGroupItem["nested_agent_sessions"]>[number],
        ],
      },
    ];

    expect(groupedExecutionStatuses(items)).toEqual([
      "completed",
      "running",
      "scheduled",
      "failed",
    ]);
  });
});
