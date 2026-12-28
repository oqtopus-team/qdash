import { describe, expect, it } from "vite-plus/test";

import {
  formatBytes,
  formatMilliseconds,
  formatRate,
  rangeStart,
  rateSeries,
  volumeSeries,
} from "@/features/admin/mcpUsage";
import { chartTheme } from "@/lib/chartTheme";
import type { McpUsageTimeseriesPoint } from "@/schemas";

const idle: McpUsageTimeseriesPoint = {
  bucket_start: "2026-12-01T00:00:00Z",
  calls: 0,
  errors: 0,
  truncated: 0,
  truncation_checked: 0,
  oversized: 0,
  retry_count: 0,
  mean_duration_ms: null,
  max_response_bytes: 0,
};
const busy: McpUsageTimeseriesPoint = {
  ...idle,
  bucket_start: "2026-12-02T00:00:00Z",
  calls: 3,
  errors: 1,
  truncated: 1,
  truncation_checked: 2,
  mean_duration_ms: 123.456,
};
const theme = chartTheme(false);
const valuesOf = (series: ReturnType<typeof rateSeries>) =>
  Object.fromEntries(series.map(({ id, points }) => [id, points.map(({ value }) => value)]));

describe("rangeStart", () => {
  it("starts at the full hour and stays the same within an hour", () => {
    const start = "2026-12-28T12:00:00.000Z";
    expect(rangeStart("24h", Date.parse("2026-12-29T12:00:00Z"))).toBe(start);
    expect(rangeStart("24h", Date.parse("2026-12-29T12:59:59Z"))).toBe(start);
    expect(rangeStart("7d", Date.parse("2026-12-29T12:30:00Z"))).toBe("2026-12-22T12:00:00.000Z");
  });
});

describe("usage formats", () => {
  it.each([
    [0, 0, "—"],
    [0, 5, "0%"],
    [1, 3, "33.3%"],
    [1, 5000, "<0.1%"],
    [5, 5, "100%"],
  ])("formats %i of %i as %s", (part, whole, text) => {
    expect(formatRate(part, whole)).toBe(text);
  });

  it.each([
    [null, "—"],
    [0, "0 B"],
    [1023, "1023 B"],
    [65_536, "64 KiB"],
    [1_572_864, "1.5 MiB"],
  ])("formats %s bytes as %s", (bytes, text) => {
    expect(formatBytes(bytes)).toBe(text);
  });

  it.each([
    [null, "—"],
    [12.4, "12 ms"],
    [1234, "1.23 s"],
  ])("formats %s ms as %s", (ms, text) => {
    expect(formatMilliseconds(ms)).toBe(text);
  });
});

describe("usage series", () => {
  it("draws an idle bucket as zero calls", () => {
    expect(valuesOf(volumeSeries([idle, busy], theme))).toEqual({
      calls: [0, 3],
      errors: [0, 1],
      truncated: [0, 1],
      oversized: [0, 0],
    });
  });

  it("leaves a rate or mean without a denominator out instead of drawing zero", () => {
    expect(valuesOf(rateSeries([idle, busy], theme))).toEqual({
      "error-rate": [33.33],
      "truncation-rate": [50],
      "mean-duration": [123.5],
    });
    const unchecked = { ...busy, truncated: 0, truncation_checked: 0 };
    expect(valuesOf(rateSeries([unchecked], theme))["truncation-rate"]).toEqual([]);
  });

  it("puts the duration on its own axis", () => {
    expect(rateSeries([busy], theme).map(({ axis }) => axis)).toEqual([
      "primary",
      "primary",
      "secondary",
    ]);
  });
});
