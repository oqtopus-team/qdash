import type { TimeSeries, TimeSeriesMarker } from "@/components/charts/timeSeries";
import { seriesColor, type ChartTheme } from "@/lib/chartTheme";
import { toTimestampMs } from "@/lib/utils/datetime";
import type { McpUsageTimeseriesPoint } from "@/schemas";

const HOUR_MS = 3_600_000;
const KIB = 1024;

/** Shown where a rate or a mean has nothing to divide by, which is not the same as zero. */
export const NO_VALUE = "—";

export const USAGE_RANGES = [
  { value: "24h", label: "Last 24 hours", hours: 24 },
  { value: "7d", label: "Last 7 days", hours: 7 * 24 },
  { value: "30d", label: "Last 30 days", hours: 30 * 24 },
  { value: "90d", label: "Last 90 days", hours: 90 * 24 },
] as const;
export type UsageRange = (typeof USAGE_RANGES)[number]["value"];

/**
 * Start of a range that ends now, at the full hour the API counts from. It changes once an hour,
 * so it can be part of a query key.
 */
export function rangeStart(range: UsageRange, nowMs: number): string {
  const hours = USAGE_RANGES.find(({ value }) => value === range)?.hours ?? 0;
  return new Date((Math.floor(nowMs / HOUR_MS) - hours) * HOUR_MS).toISOString();
}

export function formatCount(count: number): string {
  return count.toLocaleString("en-US");
}

export function formatRate(part: number, whole: number): string {
  if (whole === 0) return NO_VALUE;
  const percent = (part / whole) * 100;
  return percent > 0 && percent < 0.1 ? "<0.1%" : `${Number(percent.toFixed(1))}%`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return NO_VALUE;
  if (bytes < KIB) return `${bytes} B`;
  const kib = bytes / KIB;
  return kib < KIB ? `${Number(kib.toFixed(1))} KiB` : `${Number((kib / KIB).toFixed(1))} MiB`;
}

export function formatMilliseconds(ms: number | null | undefined): string {
  if (ms == null) return NO_VALUE;
  return ms < 1000 ? `${Math.round(ms)} ms` : `${Number((ms / 1000).toFixed(2))} s`;
}

/** One series; a bucket for which `read` returns null has no point instead of a false zero. */
function usageSeries(
  points: readonly McpUsageTimeseriesPoint[],
  options: Omit<TimeSeries, "points">,
  read: (point: McpUsageTimeseriesPoint) => number | null,
): TimeSeries {
  return {
    ...options,
    points: points.flatMap((point) => {
      const value = read(point);
      return value === null ? [] : [{ timestampMs: toTimestampMs(point.bucket_start), value }];
    }),
  };
}

const rounded = (value: number, digits: number) => Number(value.toFixed(digits));
const percentage = (part: number, whole: number) =>
  whole === 0 ? null : rounded((part / whole) * 100, 2);

/**
 * How a measure looks in both charts. The palette's hues alone are hard to tell apart with a color
 * vision deficiency, so line and marker differ as well.
 */
function measureStyles(theme: ChartTheme) {
  const style = (color: string, dashed: boolean, marker: TimeSeriesMarker) => ({
    color,
    dashed,
    marker,
  });
  return {
    calls: style(theme.accent, false, "circle"),
    errors: style(theme.fail, false, "diamond"),
    truncated: style(seriesColor(theme, 2), true, "circle"),
    oversized: style(seriesColor(theme, 6), true, "diamond"),
    duration: style(theme.secondary, true, "diamond"),
  };
}

export function volumeSeries(
  points: readonly McpUsageTimeseriesPoint[],
  theme: ChartTheme,
): TimeSeries[] {
  const { calls, errors, truncated, oversized } = measureStyles(theme);
  const axis = "primary";
  return [
    usageSeries(points, { id: "calls", label: "Calls", axis, ...calls }, (p) => p.calls),
    usageSeries(points, { id: "errors", label: "Errors", axis, ...errors }, (p) => p.errors),
    usageSeries(
      points,
      { id: "truncated", label: "Truncated", axis, ...truncated },
      (p) => p.truncated,
    ),
    usageSeries(
      points,
      { id: "oversized", label: "Oversized", axis, ...oversized },
      (p) => p.oversized,
    ),
  ];
}

export function rateSeries(
  points: readonly McpUsageTimeseriesPoint[],
  theme: ChartTheme,
): TimeSeries[] {
  const { errors, truncated, duration } = measureStyles(theme);
  return [
    usageSeries(
      points,
      { id: "error-rate", label: "Error rate", axis: "primary", unit: "%", ...errors },
      (p) => percentage(p.errors, p.calls),
    ),
    usageSeries(
      points,
      { id: "truncation-rate", label: "Truncation rate", axis: "primary", unit: "%", ...truncated },
      (p) => percentage(p.truncated, p.truncation_checked),
    ),
    usageSeries(
      points,
      { id: "mean-duration", label: "Mean duration", axis: "secondary", unit: "ms", ...duration },
      (p) => (p.mean_duration_ms === null ? null : rounded(p.mean_duration_ms, 1)),
    ),
  ];
}
