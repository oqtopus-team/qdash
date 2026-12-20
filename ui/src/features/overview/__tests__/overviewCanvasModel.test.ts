// @vitest-environment happy-dom
import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vite-plus/test";

import { useOverviewCouplingModel } from "../overviewCanvasModel";

// A heavy-hex-like slope: qubit 1 sits two columns right and one row down of qubit 0.
vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => ({
    qubits: { 0: { row: 0, col: 0 }, 1: { row: 1, col: 2 }, 2: { row: 0, col: 2 } },
    couplings: [
      [0, 1],
      [2, 1],
    ],
  }),
}));

function model(presentation: "metric" | "summary") {
  return renderHook(() =>
    useOverviewCouplingModel({
      metricData: null,
      unit: "",
      topologyId: "slanted",
      colors: ["#000000", "#ffffff"],
      presentation,
    }),
  ).result.current;
}

describe("useOverviewCouplingModel", () => {
  it("keeps the true cell offset of each coupling for its arrow and bar", () => {
    const { couplingById } = model("metric");
    expect(couplingById.get("0-1")).toMatchObject({ dirX: 2, dirY: 1 });
    expect(couplingById.get("2-1")).toMatchObject({ dirX: 0, dirY: 1 });
  });

  it("bounds a diagonal summary bar by its rotated extent and keeps straight bars thin", () => {
    const { items } = model("summary");
    const diagonal = items.find((item) => item.id === "0-1")!;
    const vertical = items.find((item) => item.id === "2-1")!;
    const angle = Math.atan2(1, 2);

    expect(diagonal.halfWidth).toBeCloseTo(0.37 * Math.cos(angle) + 0.14 * Math.sin(angle));
    expect(diagonal.halfHeight).toBeCloseTo(0.37 * Math.sin(angle) + 0.14 * Math.cos(angle));
    expect(vertical.halfWidth).toBeCloseTo(0.14);
    expect(vertical.halfHeight).toBeCloseTo(0.37);
  });

  it("keeps metric badges upright whatever the slope", () => {
    const diagonal = model("metric").items.find((item) => item.id === "0-1")!;
    expect(diagonal.halfWidth).toBeCloseTo(0.36);
    expect(diagonal.halfHeight).toBeCloseTo(0.25);
  });
});
