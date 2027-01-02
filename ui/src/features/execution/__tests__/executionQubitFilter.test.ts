import { describe, expect, it } from "vite-plus/test";

import {
  buildQubitFilterPredicate,
  type MuxQubitGroup,
} from "@/features/execution/executionQubitFilter";
import { buildQubitMatrix } from "@/features/execution/executionQubitMatrix";

const matching = (query: string, qids: readonly string[], muxGroups?: readonly MuxQubitGroup[]) => {
  const predicate = buildQubitFilterPredicate(query, muxGroups);
  return predicate ? qids.filter(predicate) : null;
};

const QIDS = ["0", "1", "4", "7", "15", "16", "63", "64", "0-1", "4-5"];

const MUX_GROUPS: readonly MuxQubitGroup[] = [
  { muxId: 0, qids: [0, 1, 2, 3] },
  { muxId: 1, qids: [4, 5, 6, 7] },
  { muxId: 3, qids: [12, 13, 14, 15] },
];

describe("buildQubitFilterPredicate", () => {
  it("keeps every qubit for an empty or blank filter", () => {
    expect(buildQubitFilterPredicate("")).toBeNull();
    expect(buildQubitFilterPredicate("  , ")).toBeNull();
  });

  it("names one qubit with or without its Q", () => {
    expect(matching("4", QIDS)).toEqual(["4"]);
    expect(matching("Q4", QIDS)).toEqual(["4"]);
    expect(matching("q15", QIDS)).toEqual(["15"]);
  });

  it("names a range of qubits in either order", () => {
    expect(matching("0-15", QIDS)).toEqual(["0", "1", "4", "7", "15"]);
    expect(matching("Q16-Q63", QIDS)).toEqual(["16", "63"]);
    expect(matching("15-0", QIDS)).toEqual(["0", "1", "4", "7", "15"]);
  });

  it("resolves MUX tokens strictly from the chip topology's muxGroups", () => {
    expect(matching("mux0", QIDS, MUX_GROUPS)).toEqual(["0", "1"]);
    expect(matching("mux:1", QIDS, MUX_GROUPS)).toEqual(["4", "7"]);
    expect(matching("m0-3", QIDS, MUX_GROUPS)).toEqual(["0", "1", "4", "7", "15"]);
  });

  it("supports non-4Q and non-contiguous MUX layouts from topology definitions", () => {
    const customMuxes: readonly MuxQubitGroup[] = [
      { muxId: 2, qids: [1, 16, 63] },
      { muxId: 5, qids: [64] },
    ];
    expect(matching("mux2", QIDS, customMuxes)).toEqual(["1", "16", "63"]);
    expect(matching("m2-5", QIDS, customMuxes)).toEqual(["1", "16", "63", "64"]);
    expect(matching("mux0", QIDS, customMuxes)).toEqual([]);
  });

  it("does not assume 4 qubits per MUX when the topology declares no MUX groups", () => {
    expect(matching("mux0", QIDS, [])).toEqual([]);
    expect(matching("mux0", QIDS)).toEqual([]);
  });

  it("combines tokens separated by commas or spaces", () => {
    expect(matching("Q4, Q8 63", QIDS)).toEqual(["4", "63"]);
    expect(matching("mux0 64", QIDS, MUX_GROUPS)).toEqual(["0", "1", "64"]);
  });

  it("finds other targets by exact coupling name or non-numeric substring", () => {
    expect(matching("4-5", QIDS)).toEqual(["4", "4-5"]);
    expect(matching("0-1", [...QIDS, "10-11", "20-19"])).toEqual(["0", "1", "0-1"]);
    expect(matching("-5", QIDS)).toEqual(["4-5"]);
    expect(matching("x", QIDS)).toEqual([]);
  });
});

describe("buildQubitMatrix", () => {
  it("preserves failed attempts in failedByNode even when a later retry completes", () => {
    const matrix = buildQubitMatrix([
      { node_id: "n1", task_id: "t-fail", qid: "4", name: "CheckRabi", status: "failed" },
      { node_id: "n1", task_id: "t-ok", qid: "4", name: "CheckRabi", status: "completed" },
    ]);
    expect(matrix).not.toBeNull();
    expect(matrix!.byNode.get("n1")?.[0]?.taskId).toBe("t-ok");
    expect(matrix!.failedQids.has("4")).toBe(true);
    expect(matrix!.failedByNode.get("n1")?.map((c) => c.taskId)).toEqual(["t-fail"]);
  });
});
