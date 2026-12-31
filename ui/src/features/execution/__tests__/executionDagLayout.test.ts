import { describe, expect, it } from "vite-plus/test";

import { dagTopologyKey, layoutDagTopology } from "@/features/execution/executionDagLayout";

const SIZE = { width: 100, height: 50 };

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
});
