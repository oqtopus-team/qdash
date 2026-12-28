import { describe, expect, it } from "vite-plus/test";

import {
  alignTimeSeries,
  formatMeasurement,
  formatTimestamp,
  formatTimeTicks,
  formatValueTicks,
  fullTimeRange,
  observationsNear,
  readTimeSeriesPoint,
  valueRange,
  type TimeSeriesPoint,
} from "@/components/charts/timeSeries";

const T0 = Date.parse("2026-01-01T00:00:00Z");
const T0_SECONDS = T0 / 1000;

/** A series with one point per `[seconds after T0, value, error]`. */
const series = (
  ...points: [number, number, (number | null)?][]
): { points: TimeSeriesPoint[] } => ({
  points: points.map(([seconds, value, error]) => ({
    timestampMs: T0 + seconds * 1000,
    value,
    error,
  })),
});

const observationsOf = (...args: Parameters<typeof series>) =>
  alignTimeSeries([series(...args)]).observations;

describe("readTimeSeriesPoint", () => {
  const calibrated_at = "2026-01-01T00:00:00";

  it("reads a naive API time as UTC and keeps a measured zero", () => {
    expect(readTimeSeriesPoint({ calibrated_at, value: 0, error: 0 })).toEqual({
      timestampMs: T0,
      value: 0,
      error: 0,
    });
    expect(readTimeSeriesPoint({ calibrated_at, value: "4.5" })).toMatchObject({
      value: 4.5,
      error: null,
    });
  });

  it.each([null, undefined, "", " ", "n/a", Number.NaN, Infinity, true])(
    "returns null for the value %o instead of a zero",
    (value) => {
      expect(readTimeSeriesPoint({ calibrated_at, value })).toBeNull();
    },
  );

  it.each([null, undefined, "", "not a date"])("returns null for the time %o", (time) => {
    expect(readTimeSeriesPoint({ calibrated_at: time, value: 1 })).toBeNull();
  });
});

describe("alignTimeSeries", () => {
  it("merges unsorted times into ascending seconds with null gaps", () => {
    const { x, ys } = alignTimeSeries([series([20, 3], [0, 1], [10, 2]), series([15, 5], [10, 4])]);

    expect(x).toEqual([0, 10, 15, 20].map((seconds) => T0_SECONDS + seconds));
    expect(ys).toEqual([
      [1, 2, null, 3],
      [null, 4, 5, null],
    ]);
  });

  it("keeps zero and drops values and times that are not finite", () => {
    const { x, ys, observations } = alignTimeSeries([
      series([0, 0], [10, Number.NaN], [20, Infinity], [30, -Infinity], [Number.NaN, 1]),
    ]);

    expect(x).toEqual([T0_SECONDS]);
    expect(ys).toEqual([[0]]);
    expect(observations).toHaveLength(1);
  });

  it("keeps an observation whose error is not finite, without the error", () => {
    const errors = observationsOf([0, 1, Number.NaN], [1, 1, null], [2, 1, 0]).map(
      ({ error }) => error,
    );
    expect(errors).toEqual([null, null, 0]);
  });

  it("keeps every observation of one series at the same time", () => {
    const { x, ys, observations } = alignTimeSeries([series([0, 1], [0, 2])]);

    expect(x).toHaveLength(1);
    expect(ys).toEqual([[2]]);
    expect(observations.map(({ value }) => value)).toEqual([1, 2]);
  });

  it("keeps a slot for a series without points", () => {
    expect(alignTimeSeries([series(), series([0, 1])]).ys).toEqual([[null], [1]]);
    expect(alignTimeSeries([])).toEqual({ x: [], ys: [], observations: [] });
  });
});

describe("valueRange", () => {
  it("holds the whole error bar of every observation", () => {
    const [min, max] = valueRange(observationsOf([0, 10, 5], [1, 12, 1], [2, 11, null]));

    expect(min).toBeLessThan(5);
    expect(max).toBeGreaterThan(15);
  });

  it.each([0, 5, -5])("gives equal values of %d a range around them", (value) => {
    const [min, max] = valueRange(observationsOf([0, value], [1, value]));

    expect(min).toBeLessThan(value);
    expect(max).toBeGreaterThan(value);
  });

  it("has a usable range without observations", () => {
    expect(valueRange([])).toEqual([0, 1]);
  });
});

describe("fullTimeRange", () => {
  it("leaves room for the first and last markers", () => {
    expect(fullTimeRange([0, 50, 100])).toEqual([-3, 103]);
  });

  it("centers a single time in one day", () => {
    expect(fullTimeRange([100_000])).toEqual([100_000 - 43_200, 100_000 + 43_200]);
    expect(fullTimeRange([])).toBeNull();
  });
});

describe("observationsNear", () => {
  const observations = alignTimeSeries([
    series([0, 1], [100, 2]),
    series([1, 3], [60, 4]),
  ]).observations;
  const near = (
    seconds: number,
    tolerance: number,
    accept: Parameters<typeof observationsNear>[3] = () => true,
  ) =>
    observationsNear(observations, T0_SECONDS + seconds, tolerance, accept).map(
      ({ value }) => value,
    );

  it("groups the observations around the nearest one", () => {
    expect(near(10, 2)).toEqual([1, 3]);
    expect(near(10, 0)).toEqual([3]);
    expect(near(79, 2)).toEqual([4]);
    expect(near(81, 2)).toEqual([2]);
    expect(near(-50, 0)).toEqual([1]);
    expect(near(500, 0)).toEqual([2]);
  });

  it("looks past observations that are not accepted", () => {
    expect(near(61, 2, ({ seriesIndex }) => seriesIndex === 0)).toEqual([2]);
    expect(near(61, 2, () => false)).toEqual([]);
  });
});

describe("tick and value formats", () => {
  it("shows times in JST", () => {
    expect(formatTimestamp(T0_SECONDS)).toBe("2026-01-01 09:00:00");
    // 0.123 s has no exact binary fraction.
    expect(formatTimestamp(T0_SECONDS + 0.123, "ss.SSS")).toBe("00.123");
  });

  it("adds the date to clock ticks where it changes in JST", () => {
    const ticks = [13, 14, 15, 16].map((hour) => T0_SECONDS + hour * 3600);
    expect(formatTimeTicks(ticks, 3600)).toEqual([
      "22:00\n2026-01-01",
      "23:00",
      "00:00\n2026-01-02",
      "01:00",
    ]);
  });

  it("matches the time precision to the tick step", () => {
    expect(formatTimeTicks([T0_SECONDS], 86_400)).toEqual(["2026-01-01"]);
    expect(formatTimeTicks([T0_SECONDS], 5)).toEqual(["09:00:00\n2026-01-01"]);
    expect(formatTimeTicks([T0_SECONDS + 0.25], 0.25)).toEqual(["09:00:00.250\n2026-01-01"]);
  });

  it("shares one power of ten between very small or large value ticks", () => {
    expect(formatValueTicks([0, 2.5, 5], 2.5)).toEqual(["0.0", "2.5", "5.0"]);
    expect(formatValueTicks([0, 0.00001, 0.00002], 0.00001)).toEqual(["0", "1e-5", "2e-5"]);
    expect(formatValueTicks([4.5e9, 5e9], 0.5e9)).toEqual(["4.5e9", "5.0e9"]);
    expect(formatValueTicks([0], 1)).toEqual(["0"]);
  });

  it("formats a value with its error and unit", () => {
    expect(formatMeasurement(45.2, 0.3, "μs")).toBe("45.2 ± 0.3 μs");
    expect(formatMeasurement(0, null, "a.u.")).toBe("0 a.u.");
    expect(formatMeasurement(5.123456789, 0)).toBe("5.1234568 ± 0");
    expect(formatMeasurement(1.23e-6, 2e-8)).toBe("1.23e-6 ± 2e-8");
  });
});
