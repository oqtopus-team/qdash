/** One metric's values keyed by qubit or coupling ID; `null` marks a missing value. */
export type CdfMetricData = Record<string, { value: number | null }>;

/** Vertices of an empirical CDF, drawn as horizontal-then-vertical steps. */
export interface Cdf {
  /** Strictly increasing values, extended past both ends of the data. */
  x: number[];
  /** Cumulative percentage reached at each `x`, from 0 to 100. */
  y: number[];
  median: number;
  n: number;
}

/** Several CDFs sampled on one shared x axis. */
interface AlignedCdfs {
  x: number[];
  ys: number[][];
}

/** Space added on each side of the data so the 0% and 100% levels stay visible. */
function edgeExtension(min: number, max: number): number {
  // Equal values have no range, so derive a width from their magnitude, or from 1 at zero.
  return (max - min) * 0.05 || Math.abs(min) * 0.05 || 1;
}

/** Returns `null` when the metric has no finite value. A measured `0` counts as a value. */
export function calculateCdf(data: CdfMetricData | null): Cdf | null {
  if (!data) return null;
  const values = Object.values(data)
    .map((item) => item.value)
    .filter((value): value is number => value !== null && Number.isFinite(value))
    .sort((a, b) => a - b);
  const n = values.length;
  if (n === 0) return null;

  const min = values[0];
  const max = values[n - 1];
  const extension = edgeExtension(min, max);

  const x = [min - extension];
  const y = [0];
  values.forEach((value, index) => {
    // Tied values make one step, so only the level after the last of them is kept.
    if (value === values[index + 1]) return;
    x.push(value);
    y.push(((index + 1) / n) * 100);
  });
  x.push(max + extension);
  y.push(100);

  return { x, y, median: values[Math.floor(n / 2)], n };
}

/**
 * Samples each CDF on the sorted union of their x values. A CDF holds its last level between its
 * own steps, 0% before its first vertex, and 100% after its last, so every series has a value at
 * every x.
 */
export function alignCdfs(cdfs: readonly Cdf[]): AlignedCdfs {
  const x = [...new Set(cdfs.flatMap((cdf) => cdf.x))].sort((a, b) => a - b);
  const ys = cdfs.map((cdf) => {
    let next = 0;
    let level = 0;
    return x.map((value) => {
      while (next < cdf.x.length && cdf.x[next] <= value) {
        level = cdf.y[next];
        next += 1;
      }
      return level;
    });
  });
  return { x, ys };
}

/** Formats axis ticks with just enough decimals to tell steps of `increment` apart. */
export function formatTicks(ticks: readonly number[], increment: number): string[] {
  let decimals = 0;
  while (decimals < 15) {
    const scaled = increment * 10 ** decimals;
    if (scaled > 0.5 && Math.abs(scaled - Math.round(scaled)) < 1e-6) break;
    decimals += 1;
  }
  return ticks.map((tick) => tick.toFixed(decimals));
}

/** Index of the greatest `x` at or below `value`: the vertex whose level a CDF holds there. */
export function heldIndex(x: readonly number[], value: number): number {
  let low = 0;
  let high = x.length - 1;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (x[middle] <= value) low = middle;
    else high = middle - 1;
  }
  return low;
}
