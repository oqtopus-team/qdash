import { describe, expect, it } from "vite-plus/test";

import { buildMuxGroupBoxes } from "@/lib/utils/mux-groups";

import {
  couplingItems,
  couplingPairKey,
  pairsFromCouplingIds,
  placeCouplings,
  resolveChipCanvasSearch,
} from "../chipCanvasCouplings";

const positions: Record<number, { row: number; col: number }> = {
  0: { row: 0, col: 0 },
  1: { row: 0, col: 1 },
  2: { row: 1, col: 0 },
  3: { row: 1, col: 1 },
};
const positionOf = (qid: number) => positions[qid] ?? null;

describe("coupling placement", () => {
  it("keys both directions alike and dedupes data IDs into pairs", () => {
    expect(couplingPairKey(3, 1)).toBe("1-3");
    // One pair per qubit pair, in the direction first seen.
    expect(pairsFromCouplingIds(["1-0", "0-1", "2-3", "bad", "4-1"])).toEqual([
      [1, 0],
      [2, 3],
      [4, 1],
    ]);
  });

  it("places couplings at midpoints and follows the direction toggle", () => {
    const forward = placeCouplings(
      [
        [0, 1],
        [0, 2],
      ],
      false,
      positionOf,
    );
    expect(forward).toEqual([
      { id: "0-1", source: 0, target: 1, row: 0, col: 0.5 },
      { id: "0-2", source: 0, target: 2, row: 0.5, col: 0 },
    ]);
    const reversed = placeCouplings([[0, 1]], true, positionOf, (id) => id !== "9-9");
    expect(reversed.map((c) => c.id)).toEqual(["1-0"]);
    expect(placeCouplings([[0, 9]], false, positionOf)).toEqual([]);
    expect(couplingItems(forward, 0.3, 0.2)[1]).toEqual({
      id: "0-2",
      row: 0.5,
      col: 0,
      halfWidth: 0.3,
      halfHeight: 0.2,
    });
  });
});

describe("resolveChipCanvasSearch", () => {
  const muxGroups = buildMuxGroupBoxes({ 0: [0, 1, 2, 3] }, positions);
  const options = {
    muxGroups,
    qubitCell: positionOf,
    couplingItem: (a: number, b: number) => (couplingPairKey(a, b) === "0-1" ? "1-0" : null),
  };

  it("finds a coupling in either direction and with Q prefixes", () => {
    for (const query of ["0-1", "1-0", "Q0-Q1", "q1 - q0"]) {
      expect(resolveChipCanvasSearch(query, options)).toEqual({ kind: "item", id: "1-0" });
    }
    expect(resolveChipCanvasSearch("2-3", options)).toBeNull();
  });

  it("frames a qubit's cell when it is not selectable, and a MUX", () => {
    expect(resolveChipCanvasSearch("Q3", options)).toEqual({
      kind: "region",
      bounds: { rowStart: 1, rowEnd: 1, colStart: 1, colEnd: 1 },
      select: null,
    });
    expect(resolveChipCanvasSearch("m0", options)).toEqual({
      kind: "region",
      bounds: { rowStart: 0, rowEnd: 1, colStart: 0, colEnd: 1 },
      select: null,
    });
    expect(resolveChipCanvasSearch("MUX 7", options)).toBeNull();
    expect(resolveChipCanvasSearch("Q99", options)).toBeNull();
    expect(resolveChipCanvasSearch("hello", options)).toBeNull();
  });

  it("accepts spaced queries and rejects long whitespace runs quickly", () => {
    for (const query of ["  1   0 ", "Q0 _ Q1", "q0->q1", "0→1"]) {
      expect(resolveChipCanvasSearch(query, options)).toEqual({ kind: "item", id: "1-0" });
    }
    expect(resolveChipCanvasSearch("MUX   0", options)?.kind).toBe("region");

    const started = performance.now();
    for (const query of ["1" + " ".repeat(1600) + "x", "q" + " \t".repeat(5000) + "1-"]) {
      expect(resolveChipCanvasSearch(query, options)).toBeNull();
    }
    expect(performance.now() - started).toBeLessThan(50);
  });

  it("selects a qubit item when the canvas has one", () => {
    expect(resolveChipCanvasSearch("Q02", { ...options, qubitItem: (qid) => String(qid) })).toEqual(
      { kind: "item", id: "2" },
    );
  });
});
