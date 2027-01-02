import { describe, expect, it } from "vite-plus/test";

import {
  DAG_END_ID,
  DAG_START_ID,
  type DagNodeSize,
  dagTopologyKey,
  layoutDagTopology,
} from "@/features/execution/executionDagLayout";

const SIZE = { width: 100, height: 50 };

/** `a0 → a1 → … `, a chain of `length` nodes. */
function chain(length: number) {
  const ids = Array.from({ length }, (_, index) => `a${index}`);
  return dagTopologyKey(
    ids,
    ids.slice(1).map((target, index) => ({ source: ids[index], target })),
  );
}

describe("dagTopologyKey", () => {
  it("is the same for one structure in any order", () => {
    const edges = [
      { source: "a", target: "b" },
      { source: "b", target: "c" },
    ];

    expect(dagTopologyKey(["c", "a", "b"], [...edges].reverse())).toBe(
      dagTopologyKey(["a", "b", "c"], edges),
    );
  });

  it("changes when a node or an edge comes", () => {
    const key = dagTopologyKey(["a", "b"], []);

    expect(dagTopologyKey(["a", "b", "c"], [])).not.toBe(key);
    expect(dagTopologyKey(["a", "b"], [{ source: "a", target: "b" }])).not.toBe(key);
  });
});

describe("layoutDagTopology", () => {
  it("places a target to the right of its source", () => {
    const { positions } = layoutDagTopology(
      dagTopologyKey(["b", "a"], [{ source: "a", target: "b" }]),
      SIZE,
    );

    expect(positions.get("b")!.x).toBeGreaterThan(positions.get("a")!.x + SIZE.width);
  });

  it("places IDs that name a property of every object", () => {
    const names = ["constructor", "__proto__", "toString", "b"];
    const edges = names.slice(1).map((target, index) => ({ source: names[index], target }));

    const { positions } = layoutDagTopology(dagTopologyKey(names, edges), SIZE);

    const xs = names.map((name) => positions.get(name)!.x);
    expect(xs).toEqual([...xs].sort((a, b) => a - b));
    expect(new Set(xs).size).toBe(names.length);
  });

  it("leaves out an edge from a node that is not drawn", () => {
    const { positions, edges } = layoutDagTopology(
      dagTopologyKey(["a"], [{ source: "missing", target: "a" }]),
      SIZE,
    );

    expect([...positions]).toEqual([["a", { x: 0, y: 0 }]]);
    expect(edges).toEqual([]);
  });

  it("lays out a graph without nodes", () => {
    expect(layoutDagTopology(dagTopologyKey([], []), SIZE).positions.size).toBe(0);
  });

  it("wraps a chain of six or more nodes into two rows, the first one longer, when asked", () => {
    const { positions } = layoutDagTopology(chain(9), { ...SIZE, wrapChains: true });

    const rows = [0, 1].map((row) =>
      [...positions].filter(([, { y }]) => y === row * (SIZE.height + 68)).map(([id]) => id),
    );
    expect(rows).toEqual([
      ["a0", "a1", "a2", "a3", "a4"],
      ["a5", "a6", "a7", "a8"],
    ]);
    expect(positions.get("a1")!.x).toBe(SIZE.width + 36);
    expect(positions.get("a5")!.x).toBe(0);
  });

  it("keeps a chain of five and an unasked chain in one row, and a branching graph with Dagre", () => {
    const rowCount = (key: string, size: DagNodeSize = { ...SIZE, wrapChains: true }) =>
      new Set([...layoutDagTopology(key, size).positions.values()].map(({ y }) => y)).size;

    expect(rowCount(chain(5))).toBe(1);
    expect(rowCount(chain(9), SIZE)).toBe(1);
    // Seven nodes, but a0 also leads straight to a6: Dagre ranks them, it is not wrapped.
    const ids = ["a0", "a1", "a2", "a3", "a4", "a5", "a6"];
    const branching = dagTopologyKey(ids, [
      ...ids.slice(1).map((target, index) => ({ source: ids[index], target })),
      { source: "a0", target: "a6" },
    ]);
    const { positions } = layoutDagTopology(branching, { ...SIZE, wrapChains: true });
    const xs = ids.map((id) => positions.get(id)!.x);
    expect(xs).toEqual([...xs].sort((a, b) => a - b));
    expect(new Set(xs).size).toBe(ids.length);
  });

  it("frames the graph with a Start dot before its roots and an End dot after its leaves", () => {
    const terminals = { width: 20, height: 10, gap: 5 };
    const { positions, edges } = layoutDagTopology(
      dagTopologyKey(
        ["root", "a", "b"],
        [
          { source: "root", target: "a" },
          { source: "root", target: "b" },
        ],
      ),
      { ...SIZE, terminals },
    );

    const root = positions.get("root")!;
    expect(positions.get(DAG_START_ID)).toEqual({
      x: root.x - terminals.gap - terminals.width,
      y: root.y + SIZE.height / 2 - terminals.height / 2,
    });
    const end = positions.get(DAG_END_ID)!;
    const leaves = [positions.get("a")!, positions.get("b")!];
    expect(end.x).toBe(Math.max(...leaves.map(({ x }) => x)) + SIZE.width + terminals.gap);
    expect(end.y).toBe((leaves[0].y + leaves[1].y) / 2 + SIZE.height / 2 - terminals.height / 2);
    expect(edges).toEqual([
      { source: "root", target: "a" },
      { source: "root", target: "b" },
      { source: DAG_START_ID, target: "root" },
      { source: "a", target: DAG_END_ID },
      { source: "b", target: DAG_END_ID },
    ]);
  });
});
