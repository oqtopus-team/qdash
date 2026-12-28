// @vitest-environment happy-dom
import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useQubitTimeseries } from "@/hooks/useQubitTimeseries";

const api = vi.hoisted(() => ({ data: undefined as unknown }));
vi.mock("@/client/task-result/task-result", () => ({
  useGetTimeseriesTaskResults: () => ({
    data: api.data,
    isLoading: false,
    error: null,
    refetch: vi.fn(),
  }),
}));

const config = vi.hoisted(() => ({
  qubitMetrics: [] as { key: string; unit: string; scale: number }[],
  isLoading: false,
}));
vi.mock("@/hooks/useMetricsConfig", () => ({ useMetricsConfig: () => config }));

const AT = "2026-01-01T00:00:00Z";
const T1 = { key: "t1", unit: "μs", scale: 1 };
const respond = (...points: { value: number | null; error?: number; unit?: string }[]) => ({
  data: { data: { "3": points.map((point) => ({ ...point, calibrated_at: AT })) } },
});

const OPTIONS = {
  chipId: "chip",
  qubitId: "3",
  parameter: "t1",
  tag: "daily",
  timeRange: { startAt: "", endAt: "", isStartAtLocked: false, isEndAtLocked: false },
};

const render = () => renderHook(() => useQubitTimeseries(OPTIONS)).result.current;

describe("useQubitTimeseries", () => {
  beforeEach(() => {
    config.qubitMetrics = [T1];
  });

  afterEach(() => {
    api.data = undefined;
    config.isLoading = false;
  });

  it("returns chart points, table rows, and the axis unit of its qubit", () => {
    api.data = {
      data: {
        data: {
          "3": [
            {
              value: 45.5,
              error: 0.5,
              unit: "μs",
              description: "T1 relaxation time",
              calibrated_at: "2026-01-01T00:00:00",
            },
            { value: 0, unit: "μs", calibrated_at: "2026-01-02T00:00:00Z" },
          ],
          "4": [{ value: 1, unit: "μs", calibrated_at: "2026-01-01T00:00:00Z" }],
        },
      },
    };

    const { points, tableData, metadata } = render();

    expect(points).toEqual([
      { timestampMs: Date.parse("2026-01-01T00:00:00Z"), value: 45.5, error: 0.5 },
      { timestampMs: Date.parse("2026-01-02T00:00:00Z"), value: 0, error: undefined },
    ]);
    expect(tableData.map(({ time }) => time)).toEqual([
      "2026-01-01 09:00:00",
      "2026-01-02 09:00:00",
    ]);
    expect(metadata).toEqual({ unit: "μs", description: "T1 relaxation time" });
  });

  it("leaves a missing value out of the chart instead of plotting zero", () => {
    api.data = {
      data: { data: { "3": [{ value: null, calibrated_at: "2026-01-01T00:00:00Z" }] } },
    };

    expect(render().points).toEqual([]);
  });

  it.each([
    { name: "with", metrics: [T1] },
    { name: "without", metrics: [] },
  ])("keeps one unit on the axis $name a metric config", ({ metrics }) => {
    config.qubitMetrics = metrics;
    api.data = respond(
      { value: null, unit: "ns" },
      { value: 45, error: 1, unit: "μs" },
      { value: 2, unit: "V" },
    );

    const { points, metadata, unitMismatch, tableData } = render();

    expect(points).toEqual([{ timestampMs: Date.parse(AT), value: 45, error: 1 }]);
    expect(metadata.unit).toBe("μs");
    expect(unitMismatch.notice).toMatch(/^1 of 2 points hidden/);
    expect(tableData).toContainEqual(expect.objectContaining({ value: 2, unit: "V" }));
  });

  it("shows points, table, and axis in the display unit of the metric", () => {
    config.qubitMetrics = [{ key: "t1", unit: "%", scale: 100 }];
    api.data = respond({ value: 0.5, error: 0.01, unit: "a.u." });

    const { points, metadata, tableData } = render();

    expect(points[0]).toMatchObject({ value: 50, error: 1 });
    expect(tableData[0]).toMatchObject({ value: 50, error: 1, unit: "%" });
    expect(metadata.unit).toBe("%");
  });

  it("converts units of one family when the parameter has no metric config", () => {
    config.qubitMetrics = [];
    api.data = respond(
      { value: 45, unit: "μs" },
      { value: 2000, error: 100, unit: "ns" },
      { value: 5 },
    );

    const { points, metadata } = render();

    // The unlabeled time has an unknown scale and is left out.
    expect(points).toHaveLength(2);
    expect(points[1].value).toBeCloseTo(2);
    expect(points[1].error).toBeCloseTo(0.1);
    expect(metadata.unit).toBe("μs");
  });

  it.each([
    { unit: "MHz/a.u.", configured: true },
    { unit: "MHz/a.u.", configured: false },
    { unit: "V", configured: false },
  ])("plots only exact $unit points (metric config: $configured)", ({ unit, configured }) => {
    config.qubitMetrics = configured ? [{ key: "t1", unit, scale: 1 }] : [];
    api.data = respond({ value: 2, unit }, { value: 123, unit: "a.u." }, { value: 8 });

    const { points, metadata, unitMismatch, tableData } = render();

    expect(points.map(({ value }) => value)).toEqual([2]);
    expect(metadata.unit).toBe(unit);
    expect(unitMismatch.notice).toMatch(/^2 of 3 points hidden/);
    expect(tableData.map((row) => [row.value, row.unit])).toEqual([
      [2, unit],
      [123, "a.u."],
      [8, ""],
    ]);
  });

  it("scales a fraction to the percent of an unconfigured parameter", () => {
    config.qubitMetrics = [];
    api.data = respond({ value: 99.5, unit: "%" }, { value: 0.98, unit: "a.u." });

    expect(render().points.map(({ value }) => value)).toEqual([99.5, 98]);
  });

  it("explains a chart left empty by an incompatible unit", () => {
    api.data = respond({ value: 2, unit: "V" });

    const { points, unitMismatch } = render();

    expect(points).toEqual([]);
    expect(unitMismatch.emptyMessage).toMatch(/uses a unit incompatible/);
  });

  it("is loading until the metric units are known", () => {
    config.isLoading = true;
    expect(render().isLoading).toBe(true);
  });

  it("returns no points before the response or for another qubit", () => {
    expect(render().points).toEqual([]);

    api.data = { data: { data: { "4": [] } } };
    expect(render().points).toEqual([]);
  });
});
