export interface MetricValueLike {
  value: number | null;
  stddev?: number | null;
}

export type MetricMap = { [key: string]: MetricValueLike };

export interface MetricCoverage {
  current: number;
  total: number;
  pct: number;
}

/** Picks the first label as the marker label, or null when the post has no labels. */
function representativeForumLabel(labels: string[] | undefined): string | null {
  return labels?.[0] ?? null;
}

/** Merges marker labels for a target so the first label found wins and null means a label-less post. */
export function mergeForumMarkerLabel(
  current: string | null | undefined,
  labels: string[] | undefined,
): string | null {
  return current ?? representativeForumLabel(labels);
}

export function coverageOf(metricData: MetricMap | null, total: number): MetricCoverage {
  if (!metricData || total === 0) return { current: 0, total, pct: 0 };
  const current = Object.values(metricData).filter(
    (v) => v.value !== null && v.value !== undefined,
  ).length;
  return { current, total, pct: (current / total) * 100 };
}

export function scaleData(
  raw: { [key: string]: MetricValueLike } | undefined,
  scale: number,
  metricType: "qubit" | "coupling",
): MetricMap | null {
  if (!raw) return null;
  const out: MetricMap = {};
  Object.entries(raw).forEach(([key, m]) => {
    const formattedKey =
      metricType === "qubit"
        ? key.startsWith("Q")
          ? String(parseInt(key.slice(1), 10))
          : String(parseInt(key, 10))
        : key;
    const v = m?.value;
    const sd = m?.stddev;
    out[formattedKey] = {
      value: typeof v === "number" ? v * scale : null,
      stddev: typeof sd === "number" ? sd * scale : null,
    };
  });
  return out;
}
