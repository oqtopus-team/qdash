import type { MetricConfig } from "@/hooks/useMetricsConfig";
import { formatDateTime } from "@/lib/utils/datetime";
import { scaledUnit } from "@/lib/utils/units";

export interface RawTimeSeriesPoint {
  value: number | string;
  error?: number;
  unit?: string;
}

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

function isClose(a: number, b: number): boolean {
  return Math.abs(a - b) <= 1e-9 * Math.max(Math.abs(a), Math.abs(b));
}

/**
 * Whether a value stored in `pointUnit` becomes `config.unit` when multiplied by `config.scale`.
 *
 * A frequency or time metric never accepts a point without a unit: its scale is unknown, and
 * reading a GHz value as MHz would be 1000x off. A dimensionless metric, such as `%` or
 * `a.u.`, accepts an empty unit, `a.u.`, and its own unit, since the API never converts those.
 */
export function isUnitCompatible(
  pointUnit: string | undefined,
  config: Pick<MetricConfig, "unit" | "scale">,
): boolean {
  const unit = pointUnit?.trim() ?? "";
  const target = scaledUnit(config.unit);
  if (!target) {
    return unit === "" || unit === config.unit || unit === "a.u.";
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
  // An unlabeled frequency or time keeps an empty unit rather than reading as "a.u.".
  const fallbackUnit = metricConfig && scaledUnit(metricConfig.unit) ? "" : "a.u.";
  const stored = { value, error: point.error, unit: point.unit || fallbackUnit };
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
    error: typeof point.error === "number" ? point.error * scale : point.error,
    unit,
    unitMismatch: false,
  };
}

/** Keeps the table and CSV columns; the mismatch flag only filters plotted points. */
export function tableFields({ value, error, unit }: DisplayTimeSeriesPoint) {
  return { value, error, unit };
}

type DisplayConfig = Pick<MetricConfig, "unit" | "scale"> | null | undefined;

/**
 * Builds one QID's chart series in the configured unit. Points whose unit cannot share that
 * axis are left out; they stay in the table and CSV with their stored unit.
 */
export function plotSeries(
  points: (RawTimeSeriesPoint & { calibrated_at: string })[],
  config: DisplayConfig,
): { x: string[]; y: number[]; error: number[] } | null {
  const plotted = points
    .map((point) => ({ point, display: toDisplayPoint(point, config) }))
    .filter(({ display }) => !display.unitMismatch);
  if (plotted.length === 0) return null;
  return {
    x: plotted.map(
      ({ point }) => formatDateTime(point.calibrated_at, "yyyy-MM-dd'T'HH:mm:ss") || "",
    ),
    y: plotted.map(({ display }) => display.value),
    error: plotted.map(({ display }) => display.error || 0),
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
