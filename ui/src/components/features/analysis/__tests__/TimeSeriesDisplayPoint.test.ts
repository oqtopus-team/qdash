import { describe, expect, it } from "vitest";

import {
  isUnitCompatible,
  toDisplayPoint,
} from "@/components/features/analysis/TimeSeriesView/displayPoint";

const ANHARMONICITY = { unit: "MHz", scale: 1000 };
const STATIC_ZZ = { unit: "kHz", scale: 1_000_000 };
const FIDELITY = { unit: "%", scale: 100 };

describe("toDisplayPoint", () => {
  it("scales a GHz point into a MHz metric", () => {
    const point = toDisplayPoint({ value: -0.23, error: 0.002, unit: "GHz" }, ANHARMONICITY);

    expect(point.value).toBeCloseTo(-230);
    expect(point.error).toBeCloseTo(2);
    expect(point.unit).toBe("MHz");
    expect(point.unitMismatch).toBe(false);
  });

  it("keeps a point in an incompatible unit as stored and flags it", () => {
    expect(toDisplayPoint({ value: 3, error: 0.1, unit: "ns" }, ANHARMONICITY)).toEqual({
      value: 3,
      error: 0.1,
      unit: "ns",
      unitMismatch: true,
    });
  });

  it("flags a frequency point whose scale does not reach the configured unit", () => {
    // MHz x 1000 is GHz-scaled, not MHz.
    const point = toDisplayPoint({ value: -230, unit: "MHz" }, ANHARMONICITY);

    expect(point).toMatchObject({ value: -230, unit: "MHz", unitMismatch: true });
  });

  it("shows an unlabeled percent metric in percent", () => {
    expect(toDisplayPoint({ value: 0.995, unit: "" }, FIDELITY)).toEqual({
      value: 99.5,
      error: undefined,
      unit: "%",
      unitMismatch: false,
    });
  });

  it("keeps a point already labeled in percent unscaled", () => {
    expect(toDisplayPoint({ value: 99.5, error: 0.2, unit: "%" }, FIDELITY)).toEqual({
      value: 99.5,
      error: 0.2,
      unit: "%",
      unitMismatch: false,
    });
  });

  it("scales a fractional percent metric labeled in arbitrary units", () => {
    expect(toDisplayPoint({ value: 0.995, error: 0.002, unit: "a.u." }, FIDELITY)).toMatchObject({
      value: 99.5,
      unit: "%",
      unitMismatch: false,
    });
  });

  it.each([
    ["the configured unit", "ns", false, 25],
    ["another unit of the family", "μs", true, 25],
  ])("with scale 1, accepts only %s", (_label, unit, unitMismatch, value) => {
    expect(toDisplayPoint({ value: 25, unit }, { unit: "ns", scale: 1 })).toMatchObject({
      value,
      unit,
      unitMismatch,
    });
  });

  it("keeps the value and unit of a parameter without a metric config", () => {
    expect(toDisplayPoint({ value: "4.5", error: 0.1, unit: "GHz" }, undefined)).toEqual({
      value: 4.5,
      error: 0.1,
      unit: "GHz",
      unitMismatch: false,
    });
    expect(toDisplayPoint({ value: 2 }, null).unit).toBe("a.u.");
  });

  it("reads a non-numeric value as zero", () => {
    expect(toDisplayPoint({ value: "n/a" }, { unit: "μs", scale: 1 }).value).toBe(0);
  });
});

describe("isUnitCompatible", () => {
  it.each([
    ["GHz", ANHARMONICITY, true],
    ["GHz", STATIC_ZZ, true],
    ["MHz", STATIC_ZZ, false],
    ["us", { unit: "μs", scale: 1 }, true],
    ["µs", { unit: "μs", scale: 1 }, true],
    ["ns", { unit: "μs", scale: 0.001 }, true],
    ["ms", { unit: "μs", scale: 1000 }, true],
    ["s", { unit: "ms", scale: 1000 }, true],
    ["GHz", { unit: "ns", scale: 1 }, false],
    [undefined, ANHARMONICITY, true],
    ["", FIDELITY, true],
    ["a.u.", FIDELITY, true],
    ["%", FIDELITY, true],
    ["ns", FIDELITY, false],
    ["a.u.", { unit: "a.u.", scale: 1 }, true],
    ["MHz/a.u.", { unit: "MHz/a.u.", scale: 1 }, true],
    ["GHz/a.u.", { unit: "MHz/a.u.", scale: 1 }, false],
  ])("%s with %o is %s", (unit, config, expected) => {
    expect(isUnitCompatible(unit, config)).toBe(expected);
  });
});
