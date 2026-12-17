import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { timeRangeSearchShape, useTimeRangeSearch } from "./timeRangeSearch";
import { METRIC_TYPES, type MetricType, SELECTION_MODES, type SelectionMode } from "./types";

/** The values the Metrics page URL leaves out: the route strips them from every navigation. */
export const METRICS_SEARCH_DEFAULTS = { mode: "latest", type: "qubit", metric: "t1" } as const;

/**
 * The Metrics page's URL: the chip, how each entity's value is picked (`mode`), qubit or coupling
 * metrics (`type`), the metric, and the `start` and `end` of the time range. A missing, repeated
 * or unknown `mode` or `type` reads as its default.
 */
export const metricsSearchSchema = z.object({
  chip: z.string().optional().catch(undefined),
  mode: z.enum(SELECTION_MODES).catch(METRICS_SEARCH_DEFAULTS.mode),
  type: z.enum(METRIC_TYPES).catch(METRICS_SEARCH_DEFAULTS.type),
  metric: z.string().catch(METRICS_SEARCH_DEFAULTS.metric),
  ...timeRangeSearchShape,
});

type MetricsSearch = z.output<typeof metricsSearchSchema>;

interface UseMetricsUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectionMode: SelectionMode;
  metricType: MetricType;
  selectedMetric: string;
  startDate: string;
  endDate: string;
  setSelectedChip: (chip: string) => void;
  setSelectionMode: (mode: SelectionMode) => void;
  setMetricType: (type: MetricType) => void;
  setSelectedMetric: (metric: string) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
}

const metricsRoute = getRouteApi("/_auth/metrics");

/**
 * Chip, selection mode, metric and time range of the Metrics page, kept in the URL so reload and
 * a shared link restore them. Each change replaces the current history entry, as it did under
 * `nuqs`.
 */
export function useMetricsUrlState(): UseMetricsUrlStateResult {
  const { chip, mode, type, metric, start, end } = metricsRoute.useSearch();
  const navigate = metricsRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<MetricsSearch>) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const range = useTimeRangeSearch({ start, end }, update);

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectionMode = useCallback((next: SelectionMode) => update({ mode: next }), [update]);
  const setMetricType = useCallback((next: MetricType) => update({ type: next }), [update]);
  const setSelectedMetric = useCallback((next: string) => update({ metric: next }), [update]);

  return {
    selectedChip: chip ?? "",
    selectionMode: mode,
    metricType: type,
    selectedMetric: metric,
    startDate: range.startDate,
    endDate: range.endDate,
    setSelectedChip,
    setSelectionMode,
    setMetricType,
    setSelectedMetric,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
  };
}
