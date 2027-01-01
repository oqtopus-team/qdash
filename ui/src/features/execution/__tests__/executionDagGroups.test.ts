import { describe, expect, it } from "vite-plus/test";

import {
  nodeStatusCount,
  nodeStatusCounts,
  nodeTaskResultsParams,
  orderedStatuses,
} from "@/features/execution/executionDagGroups";

import { graphNode } from "./executionGraphFixture";

describe("node status counts", () => {
  const node = graphNode({ task_name: "CheckT1", total: 7, completed: 3, failed: 1, skipped: 2 });

  it("lists only the statuses some task has", () => {
    expect(nodeStatusCounts(node)).toEqual({ failed: 1, completed: 3, skipped: 2 });
  });

  it("tells a status without tasks from one the graph does not count", () => {
    expect(nodeStatusCount(node, "running")).toBe(0);
    expect(nodeStatusCount(node, "skipped")).toBe(2);
    expect(nodeStatusCount(node, "pending")).toBeNull();
    // A server that predates the skipped count leaves it out.
    expect(nodeStatusCount({ ...node, skipped: undefined }, "skipped")).toBe(0);
  });

  it("puts the most urgent status first and unknown ones last", () => {
    expect(
      orderedStatuses({ pending: 1, completed: 5, aborted: 1, failed: 2, running: 1, skipped: 0 }),
    ).toEqual(["running", "failed", "completed", "aborted", "pending"]);
  });
});

describe("nodeTaskResultsParams", () => {
  it("selects a node by its exact ID, oldest result first", () => {
    // These three share names, so no filter by name tells them apart.
    for (const node_id of [
      '["task",null,"Rabi"]',
      '["call",null,"Rabi"]',
      '["call","coarse","Rabi"]',
    ]) {
      expect(nodeTaskResultsParams("exec-1", graphNode({ task_name: "Rabi", node_id }))).toEqual({
        execution_id: "exec-1",
        graph_node_id: node_id,
        sort_order: "asc",
      });
    }
  });
});
