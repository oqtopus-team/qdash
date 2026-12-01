import type { MetricConfig } from "@/hooks/useMetricsConfig";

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

type ScaledFamily = "frequency" | "time";

// Size of each unit in its family's SI base unit (Hz or s).
const SCALED_UNITS: Record<string, { family: ScaledFamily; factor: number }> = {
  Hz: { family: "frequency", factor: 1 },
  kHz: { family: "frequency", factor: 1e3 },
  MHz: { family: "frequency", factor: 1e6 },
  GHz: { family: "frequency", factor: 1e9 },
  s: { family: "time", factor: 1 },
  ms: { family: "time", factor: 1e-3 },
  μs: { family: "time", factor: 1e-6 },
  µs: { family: "time", factor: 1e-6 },
  us: { family: "time", factor: 1e-6 },
  ns: { family: "time", factor: 1e-9 },
};

function isClose(a: number, b: number): boolean {
  return Math.abs(a - b) <= 1e-9 * Math.max(Math.abs(a), Math.abs(b));
}

/**
 * Whether a value stored in `pointUnit` becomes `config.unit` when multiplied by `config.scale`.
 *
 * An empty unit is a legacy or dimensionless record and is assumed to be in the raw unit.
 * A dimensionless metric, such as `%` or `a.u.`, also accepts `a.u.` and its own unit, since
 * the API never converts those.
 */
export function isUnitCompatible(
  pointUnit: string | undefined,
  config: Pick<MetricConfig, "unit" | "scale">,
): boolean {
  const unit = pointUnit?.trim() ?? "";
  if (unit === "") return true;
  const target = SCALED_UNITS[config.unit];
  if (!target) {
    return unit === config.unit || unit === "a.u.";
  }
  const source = SCALED_UNITS[unit];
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
  const stored = { value, error: point.error, unit: point.unit || "a.u." };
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
