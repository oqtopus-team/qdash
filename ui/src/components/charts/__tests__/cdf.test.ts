import { describe, expect, it } from "vite-plus/test";

import { alignCdfs, calculateCdf, formatTicks, heldIndex } from "@/components/charts/cdf";

const metric = (...values: (number | null)[]) =>
  Object.fromEntries(values.map((value, index) => [`Q${index}`, { value }]));

describe("calculateCdf", () => {
  it("sorts the values and extends both ends by 5% of the range", () => {
    const cdf = calculateCdf(metric(30, 10, 20, 50));

    expect(cdf).toEqual({
      x: [8, 10, 20, 30, 50, 52],
      y: [0, 25, 50, 75, 100, 100],
      median: 30,
      n: 4,
    });
  });

  it("keeps a measured 0 and drops missing and non-finite values", () => {
    const cdf = calculateCdf(metric(0, null, Number.NaN, Number.POSITIVE_INFINITY, 10));

    expect(cdf).toMatchObject({ n: 2, median: 10, x: [-0.5, 0, 10, 10.5], y: [0, 50, 100, 100] });
  });

  it("collapses tied values into one step", () => {
    const cdf = calculateCdf(metric(1, 1, 1, 2));

    expect(cdf).toMatchObject({ n: 4, median: 1, y: [0, 75, 100, 100] });
    expect(cdf?.x.slice(1, 3)).toEqual([1, 2]);
  });

  it.each([
    { value: 40, x: [38, 40, 42] },
    { value: -40, x: [-42, -40, -38] },
    { value: 0, x: [-1, 0, 1] },
  ])("gives a single value of $value a visible step", ({ value, x }) => {
    expect(calculateCdf(metric(value))).toEqual({ x, y: [0, 100, 100], median: value, n: 1 });
  });

  it.each([
    { name: "no data", data: null },
    { name: "an empty metric", data: {} },
    { name: "only missing values", data: metric(null, Number.NaN) },
  ])("returns null for $name", ({ data }) => {
    expect(calculateCdf(data)).toBeNull();
  });
});

describe("alignCdfs", () => {
  it("holds each series' level across the union of x values", () => {
    const a = { x: [0, 1, 3, 4], y: [0, 50, 100, 100], median: 3, n: 2 };
    const b = { x: [2, 3, 5, 6], y: [0, 50, 100, 100], median: 5, n: 2 };

    expect(alignCdfs([a, b])).toEqual({
      x: [0, 1, 2, 3, 4, 5, 6],
      ys: [
        [0, 50, 50, 100, 100, 100, 100],
        [0, 0, 0, 50, 50, 100, 100],
      ],
    });
  });

  it("leaves a single series unchanged", () => {
    const cdf = { x: [0, 1, 2], y: [0, 100, 100], median: 1, n: 1 };

    expect(alignCdfs([cdf])).toEqual({ x: cdf.x, ys: [cdf.y] });
  });
});

describe("heldIndex", () => {
  it.each([
    { value: -5, index: 0 },
    { value: 0, index: 0 },
    { value: 7.8, index: 0 },
    { value: 10, index: 1 },
    { value: 19.9, index: 1 },
    { value: 20, index: 2 },
    { value: 99, index: 2 },
  ])("holds vertex $index at $value", ({ value, index }) => {
    expect(heldIndex([0, 10, 20], value)).toBe(index);
  });
});

describe("formatTicks", () => {
  it.each([
    { increment: 20, ticks: [0, 20], labels: ["0", "20"] },
    { increment: 0.25, ticks: [0, 0.25], labels: ["0.00", "0.25"] },
    { increment: 0.0002, ticks: [0.0002, 0.0004], labels: ["0.0002", "0.0004"] },
  ])("uses the decimals that a step of $increment needs", ({ increment, ticks, labels }) => {
    expect(formatTicks(ticks, increment)).toEqual(labels);
  });
});
