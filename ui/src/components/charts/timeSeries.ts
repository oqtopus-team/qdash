import { formatTicks } from "@/components/charts/cdf";
import { DEFAULT_TIMEZONE, formatDateTime, toTimestampMs } from "@/lib/utils/datetime";

export type TimeSeriesAxis = "primary" | "secondary";
export type TimeSeriesMarker = "circle" | "diamond";

export interface TimeSeriesPoint {
  timestampMs: number;
  value: number;
  /** One-sided uncertainty; `null` or omitted when the measurement reported none. */
  error?: number | null;
}

export interface TimeSeries {
  /** Identifies the series in its chart; its shown or hidden state follows the ID. */
  id: string;
  label: string;
  color: string;
  axis: TimeSeriesAxis;
  unit?: string;
  points: readonly TimeSeriesPoint[];
  /** Defaults to `true` on the secondary axis. */
  dashed?: boolean;
  /** Defaults to a diamond on the secondary axis and a circle on the primary one. */
  marker?: TimeSeriesMarker;
}

/** One finite point, tagged with its series. */
export interface Observation {
  seriesIndex: number;
  /** Unix time in seconds, the unit of uPlot's time scale. */
  x: number;
  value: number;
  error: number | null;
}

export interface AlignedTimeSeries {
  /** Distinct observation times in seconds, ascending. */
  x: number[];
  /** Per series, its value at each `x`, or `null` where it has no observation. */
  ys: (number | null)[][];
  /** Every finite observation of every series, ordered by time. */
  observations: Observation[];
}

/** The API's form of one measurement; its declared types are not checked at run time. */
interface RawMeasurement {
  calibrated_at?: string | null;
  value?: unknown;
  error?: unknown;
}

const DAY_SECONDS = 86_400;

/** Space kept on each side of the data, as a share of its span, so edge markers stay whole. */
const X_PADDING = 0.03;
const Y_PADDING = 0.08;

/** Label of the time axis, which shows every time in the UI's time zone. */
export const TIME_AXIS_LABEL = `Time (${DEFAULT_TIMEZONE === "Asia/Tokyo" ? "JST" : DEFAULT_TIMEZONE})`;

function finiteNumber(value: unknown): number | null {
  const number = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  return typeof number === "number" && Number.isFinite(number) ? number : null;
}

/**
 * Reads a measurement as a chart point. Returns `null` without a finite value or a valid time, so
 * a missing value leaves no point instead of a false zero.
 */
export function readTimeSeriesPoint(raw: RawMeasurement): TimeSeriesPoint | null {
  const timestampMs = toTimestampMs(raw.calibrated_at);
  const value = finiteNumber(raw.value);
  if (value === null || !Number.isFinite(timestampMs)) return null;
  return { timestampMs, value, error: finiteNumber(raw.error) };
}

/**
 * Samples every series on the union of their observation times. Several observations of one series
 * at the same time share an `x`: its line passes through the last one, and `observations` keeps
 * them all.
 */
export function alignTimeSeries(series: readonly Pick<TimeSeries, "points">[]): AlignedTimeSeries {
  const observations = series
    .flatMap(({ points }, seriesIndex) =>
      points
        .filter(({ timestampMs, value }) => Number.isFinite(timestampMs) && Number.isFinite(value))
        .map(({ timestampMs, value, error }) => ({
          seriesIndex,
          x: timestampMs / 1000,
          value,
          error: finiteNumber(error),
        })),
    )
    .sort((a, b) => a.x - b.x);

  const x = [...new Set(observations.map((observation) => observation.x))];
  const indexOf = new Map(x.map((time, index) => [time, index]));
  const ys = series.map(() => Array<number | null>(x.length).fill(null));
  for (const { seriesIndex, x: time, value } of observations) {
    ys[seriesIndex][indexOf.get(time) ?? 0] = value;
  }
  return { x, ys, observations };
}

/** Scale range that holds every observation with its error bar. */
export function valueRange(observations: readonly Observation[]): [number, number] {
  if (observations.length === 0) return [0, 1];
  let min = Infinity;
  let max = -Infinity;
  for (const { value, error } of observations) {
    const margin = Math.max(error ?? 0, 0);
    min = Math.min(min, value - margin);
    max = Math.max(max, value + margin);
  }
  // Equal values have no span, so derive one from their magnitude, or from 1 at zero.
  const padding = (max - min) * Y_PADDING || Math.abs(max) * Y_PADDING || 1;
  return [min - padding, max + padding];
}

/** Unzoomed range of the time axis. A single time is centered in one day. */
export function fullTimeRange(x: readonly number[]): [number, number] | null {
  if (x.length === 0) return null;
  const min = x[0];
  const max = x[x.length - 1];
  const padding = (max - min) * X_PADDING || DAY_SECONDS / 2;
  return [min - padding, max + padding];
}

/** Index of the first observation at or after `x`. */
function firstIndexFrom(observations: readonly Observation[], x: number): number {
  let low = 0;
  let high = observations.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (observations[middle].x < x) low = middle + 1;
    else high = middle;
  }
  return low;
}

/**
 * Accepted observations within `tolerance` seconds of the accepted one nearest to `x`. Qubits are
 * rarely measured at the same instant, so markers that overlap on screen read as one group.
 */
export function observationsNear(
  observations: readonly Observation[],
  x: number,
  tolerance: number,
  accept: (observation: Observation) => boolean,
): Observation[] {
  let after = firstIndexFrom(observations, x);
  let before = after - 1;
  while (after < observations.length && !accept(observations[after])) after += 1;
  while (before >= 0 && !accept(observations[before])) before -= 1;

  const next = observations[after]?.x ?? Infinity;
  const previous = observations[before]?.x ?? -Infinity;
  const nearest = next - x < x - previous ? next : previous;
  if (!Number.isFinite(nearest)) return [];

  const near: Observation[] = [];
  for (let i = firstIndexFrom(observations, nearest - tolerance); i < observations.length; i += 1) {
    if (observations[i].x > nearest + tolerance) break;
    if (accept(observations[i])) near.push(observations[i]);
  }
  return near;
}

/** Formats a scale time, in seconds, in the UI's time zone. */
export function formatTimestamp(seconds: number, format?: string): string {
  // Seconds are a binary fraction, so round back to the millisecond the point was recorded at.
  return formatDateTime(new Date(Math.round(seconds * 1000)).toISOString(), format);
}

/** Time ticks: dates from a day up, otherwise clock times with the date where it changes. */
export function formatTimeTicks(ticks: readonly number[], increment: number): string[] {
  const dates = ticks.map((tick) => formatTimestamp(tick, "yyyy-MM-dd"));
  if (increment >= DAY_SECONDS) return dates;
  const clock = increment >= 60 ? "HH:mm" : increment >= 1 ? "HH:mm:ss" : "HH:mm:ss.SSS";
  return ticks.map((tick, index) => {
    const time = formatTimestamp(tick, clock);
    return dates[index] === dates[index - 1] ? time : `${time}\n${dates[index]}`;
  });
}

/** Whether a number of this size reads better as a power of ten than as plain decimals. */
const needsExponent = (magnitude: number) =>
  magnitude > 0 && (magnitude < 1e-3 || magnitude >= 1e6);

/** Value ticks: plain decimals, or one shared power of ten for very large or small scales. */
export function formatValueTicks(ticks: readonly number[], increment: number): string[] {
  const magnitude = Math.max(...ticks.map(Math.abs));
  if (!needsExponent(magnitude)) return formatTicks(ticks, increment);
  const exponent = Math.floor(Math.log10(magnitude));
  const factor = 10 ** exponent;
  return formatTicks(
    ticks.map((tick) => tick / factor),
    increment / factor,
  ).map((mantissa) => (Number(mantissa) === 0 ? "0" : `${mantissa}e${exponent}`));
}

function significant(value: number, digits: number): string {
  const rounded = Number(value.toPrecision(digits));
  return needsExponent(Math.abs(rounded)) ? rounded.toExponential() : String(rounded);
}

/** A measured value with its error and unit, such as `45.2 ± 0.3 μs`. */
export function formatMeasurement(value: number, error: number | null, unit?: string): string {
  // Eight digits keep kHz steps of a GHz frequency apart.
  const measured = significant(value, 8);
  const uncertainty = error === null ? "" : ` ± ${significant(error, 4)}`;
  return `${measured}${uncertainty}${unit ? ` ${unit}` : ""}`;
}
