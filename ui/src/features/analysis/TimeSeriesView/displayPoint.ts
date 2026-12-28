import { readTimeSeriesPoint, type TimeSeriesPoint } from "@/components/charts/timeSeries";
import type { MetricConfig } from "@/hooks/useMetricsConfig";
import { convertScaledValue, scaledUnit } from "@/lib/utils/units";

export interface RawTimeSeriesPoint {
  value?: number | string | null;
  error?: number | null;
  unit?: string;
}

/** A point as the API returns it, with the time it was measured at. */
type RawMeasurement = RawTimeSeriesPoint & { calibrated_at?: string };

export interface DisplayTimeSeriesPoint {
  value: number;
  error?: number;
  unit: string;
  /**
   * True when the point's unit cannot be shown in the configured metric unit. Such a point
   * keeps its stored value and unit and must not be plotted on the configured-unit axis.
   */
  unitMismatch: boolean;
}

const DIMENSIONLESS_UNITS: ReadonlySet<string> = new Set(["", "a.u.", "%"]);

function isClose(a: number, b: number): boolean {
  return Math.abs(a - b) <= 1e-9 * Math.max(Math.abs(a), Math.abs(b));
}

/**
 * Whether a value stored in `pointUnit` becomes `config.unit` when multiplied by `config.scale`.
 *
 * A frequency or time metric never accepts a point without a unit: its scale is unknown, and
 * reading a GHz value as MHz would be 1000x off. A dimensionless metric, `%` or `a.u.`, accepts
 * an empty unit, `a.u.`, and its own unit, since the API never converts those. Any other unit,
 * such as `MHz/a.u.` or `V`, has no conversion and accepts only its own label.
 */
export function isUnitCompatible(
  pointUnit: string | undefined,
  config: Pick<MetricConfig, "unit" | "scale">,
): boolean {
  const unit = pointUnit?.trim() ?? "";
  const target = scaledUnit(config.unit);
  if (!target) {
    const targetUnit = config.unit.trim();
    if (unit === targetUnit) return true;
    return DIMENSIONLESS_UNITS.has(targetUnit) && (unit === "" || unit === "a.u.");
  }
  if (unit === "") return false;
  const source = scaledUnit(unit);
  if (!source || source.family !== target.family) return false;
  return isClose(source.factor / target.factor, config.scale);
}

function numericValue(value: unknown): number {
  if (typeof value === "number") return value;
  if (typeof value === "string") return Number(value) || 0;
  return 0;
}

/**
 * Converts a raw API point to the unit the axis shows.
 *
 * A configured metric is shown in its config `unit` after multiplying by `scale`. A point
 * whose unit does not match that config, and a parameter without a config, keep their own
 * value and unit.
 */
export function toDisplayPoint(
  point: RawTimeSeriesPoint,
  metricConfig: Pick<MetricConfig, "unit" | "scale"> | null | undefined,
): DisplayTimeSeriesPoint {
  const value = numericValue(point.value);
  // An unlabeled point of a metric with a physical unit keeps an empty unit, not "a.u.".
  const fallbackUnit =
    !metricConfig || DIMENSIONLESS_UNITS.has(metricConfig.unit.trim()) ? "a.u." : "";
  const error = point.error ?? undefined;
  const stored = { value, error, unit: point.unit || fallbackUnit };
  if (!metricConfig) {
    return { ...stored, unitMismatch: false };
  }
  if (!isUnitCompatible(point.unit, metricConfig)) {
    return { ...stored, unitMismatch: true };
  }
  const { unit } = metricConfig;
  // A point labeled with the display unit, such as a fidelity stored as "%", is already scaled.
  const scale = point.unit?.trim() === unit ? 1 : metricConfig.scale;
  return {
    value: value * scale,
    error: error === undefined ? undefined : error * scale,
    unit,
    unitMismatch: false,
  };
}

/** Keeps the table and CSV columns; the mismatch flag only filters plotted points. */
export function tableFields({ value, error, unit }: DisplayTimeSeriesPoint) {
  return { value, error, unit };
}

export type DisplayConfig = Pick<MetricConfig, "unit" | "scale"> | null | undefined;

/**
 * One QID's chart points in the configured unit. Points whose unit cannot share that axis are
 * left out; they stay in the table and CSV with their stored unit. A point without a finite value
 * is left out too, so the chart never shows a missing value as zero.
 */
export function plotPoints(
  points: readonly RawMeasurement[],
  config: DisplayConfig,
): TimeSeriesPoint[] {
  return points.flatMap((point) => {
    const measured = readTimeSeriesPoint(point);
    const { value, error, unitMismatch } = toDisplayPoint(point, config);
    return measured && !unitMismatch ? [{ timestampMs: measured.timestampMs, value, error }] : [];
  });
}

/**
 * Settles the unit of a parameter that has no metric config, so its points can share one axis: the
 * unit of the first measured point. Points in another frequency or time unit of the same family
 * are converted to it; `toDisplayPoint` then flags the rest as mismatched.
 */
export function withMeasuredUnit<T extends RawMeasurement>(
  points: readonly T[],
): { points: T[]; config: DisplayConfig } {
  const first = points.find((point) => readTimeSeriesPoint(point) !== null);
  if (!first) return { points: [...points], config: null };
  const unit = first.unit?.trim() || "a.u.";
  // A ratio recorded in "a.u." is a fraction of the one recorded in "%".
  const config = { unit, scale: unit === "%" ? 100 : 1 };
  return {
    config,
    points: points.map((point) => {
      const measured = readTimeSeriesPoint(point);
      if (!measured || isUnitCompatible(point.unit, config)) return point;
      const value = convertScaledValue(measured.value, point.unit, config.unit);
      if (value === null) return point;
      const error =
        measured.error == null
          ? measured.error
          : convertScaledValue(measured.error, point.unit, config.unit);
      return { ...point, value, error, unit: config.unit };
    }),
  };
}

export interface UnitMismatchSummary {
  /** Message replacing the generic empty state when every point was excluded. */
  emptyMessage: string | null;
  /** Notice shown next to the chart when only some points were excluded. */
  notice: string | null;
}

/** Counts, across the plotted axes, the returned points excluded for an incompatible unit. */
export function summarizeUnitMismatch(
  axes: [Record<string, unknown> | null | undefined, DisplayConfig][],
): UnitMismatchSummary {
  let total = 0;
  let excluded = 0;
  for (const [series, config] of axes) {
    for (const points of Object.values(series ?? {})) {
      if (!Array.isArray(points)) continue;
      for (const point of points as RawTimeSeriesPoint[]) {
        total += 1;
        if (toDisplayPoint(point, config).unitMismatch) excluded += 1;
      }
    }
  }
  if (excluded === 0) return { emptyMessage: null, notice: null };
  if (excluded === total) {
    const [subject, stored] =
      excluded === 1
        ? ["point uses a unit", "its stored value"]
        : [`${excluded} points use units`, "their stored values"];
    return {
      emptyMessage: `The returned ${subject} incompatible with the configured metric unit. See the data table for ${stored}.`,
      notice: null,
    };
  }
  return {
    emptyMessage: null,
    notice: `${excluded} of ${total} points hidden from the chart: incompatible units (shown in the table)`,
  };
}
