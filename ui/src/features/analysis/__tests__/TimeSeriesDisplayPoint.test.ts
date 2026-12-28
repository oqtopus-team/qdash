import { describe, expect, it } from "vite-plus/test";

import {
  isUnitCompatible,
  plotPoints,
  summarizeUnitMismatch,
  toDisplayPoint,
} from "@/features/analysis/TimeSeriesView/displayPoint";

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

  it("flags an unlabeled frequency point instead of assuming the raw unit", () => {
    // A seed import stored -0.35953 GHz without a unit; read as GHz-raw it would show as MHz.
    expect(toDisplayPoint({ value: -0.35953, unit: "" }, ANHARMONICITY)).toEqual({
      value: -0.35953,
      error: undefined,
      unit: "",
      unitMismatch: true,
    });
    expect(toDisplayPoint({ value: 40 }, { unit: "μs", scale: 1 })).toMatchObject({
      unit: "",
      unitMismatch: true,
    });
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

  it("keeps an unlabeled point of a custom unit unlabeled", () => {
    expect(toDisplayPoint({ value: 8 }, { unit: "MHz/a.u.", scale: 1 })).toMatchObject({
      value: 8,
      unit: "",
      unitMismatch: true,
    });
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
    [undefined, ANHARMONICITY, false],
    ["", ANHARMONICITY, false],
    ["  ", { unit: "μs", scale: 1 }, false],
    [undefined, FIDELITY, true],
    ["", FIDELITY, true],
    ["a.u.", FIDELITY, true],
    ["%", FIDELITY, true],
    ["ns", FIDELITY, false],
    ["a.u.", { unit: "a.u.", scale: 1 }, true],
    ["", { unit: "a.u.", scale: 1 }, true],
    ["MHz/a.u.", { unit: "MHz/a.u.", scale: 1 }, true],
    [" MHz/a.u. ", { unit: "MHz/a.u.", scale: 1 }, true],
    ["a.u.", { unit: "MHz/a.u.", scale: 1 }, false],
    ["", { unit: "MHz/a.u.", scale: 1 }, false],
    [undefined, { unit: "V", scale: 1 }, false],
    ["mV", { unit: "V", scale: 1 }, false],
    ["GHz/a.u.", { unit: "MHz/a.u.", scale: 1 }, false],
  ])("%s with %o is %s", (unit, config, expected) => {
    expect(isUnitCompatible(unit, config)).toBe(expected);
  });
});

const AT = "2026-01-01T00:00:00Z";

describe("plotPoints", () => {
  it("plots compatible points in the configured unit and drops mismatched ones", () => {
    const points = plotPoints(
      [
        { calibrated_at: AT, value: -0.23, error: 0.002, unit: "GHz" },
        { calibrated_at: AT, value: -0.2, unit: "V" },
        { calibrated_at: AT, value: -0.21 },
      ],
      ANHARMONICITY,
    );

    // The unlabeled point has an unknown scale and is left out like the volt one.
    expect(points).toHaveLength(1);
    expect(points[0].timestampMs).toBe(Date.parse(AT));
    expect(points[0].value).toBeCloseTo(-230);
    expect(points[0].error).toBeCloseTo(2);
  });

  it("returns no points when every point is in an incompatible unit", () => {
    expect(plotPoints([{ calibrated_at: AT, value: -0.2, unit: "V" }], ANHARMONICITY)).toEqual([]);
  });

  it("keeps a measured zero and leaves out a value that is not a number", () => {
    const points = plotPoints(
      [
        { calibrated_at: AT, value: 0, unit: "GHz" },
        { calibrated_at: AT, value: "n/a", unit: "GHz" },
        { calibrated_at: AT, value: Number.NaN, unit: "GHz" },
      ],
      ANHARMONICITY,
    );

    expect(points.map(({ value }) => value)).toEqual([0]);
  });
});

describe("summarizeUnitMismatch", () => {
  const compatible = { value: -0.23, unit: "GHz" };
  const mismatched = { value: -0.2, unit: "V" };

  it("reports nothing when every point can be plotted", () => {
    expect(summarizeUnitMismatch([[{ "0": [compatible] }, ANHARMONICITY]])).toEqual({
      emptyMessage: null,
      notice: null,
    });
  });

  it("replaces the empty state when every returned point is excluded", () => {
    const summary = summarizeUnitMismatch([
      [{ "0": [mismatched], "1": [mismatched] }, ANHARMONICITY],
      [null, STATIC_ZZ],
    ]);

    expect(summary.notice).toBeNull();
    expect(summary.emptyMessage).toBe(
      "The returned 2 points use units incompatible with the configured metric unit. " +
        "See the data table for their stored values.",
    );
  });

  it("uses the singular form when the only returned point is excluded", () => {
    expect(summarizeUnitMismatch([[{ "0": [mismatched] }, ANHARMONICITY]])).toEqual({
      emptyMessage:
        "The returned point uses a unit incompatible with the configured metric unit. " +
        "See the data table for its stored value.",
      notice: null,
    });
  });

  it("counts partial exclusions across both axes", () => {
    const summary = summarizeUnitMismatch([
      [{ "0": [compatible, mismatched] }, ANHARMONICITY],
      [
        {
          "0": [
            { value: 1, unit: "MHz" },
            { value: 2e-6, unit: "GHz" },
          ],
        },
        STATIC_ZZ,
      ],
    ]);

    expect(summary.emptyMessage).toBeNull();
    expect(summary.notice).toBe(
      "2 of 4 points hidden from the chart: incompatible units (shown in the table)",
    );
  });

  it("ignores unconfigured parameters, which keep their stored unit", () => {
    expect(summarizeUnitMismatch([[{ "0": [mismatched] }, null]]).emptyMessage).toBeNull();
  });
});
