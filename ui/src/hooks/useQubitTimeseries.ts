import { useMemo } from "react";

import type { ParameterModel } from "@/schemas";
import type { ParameterKey, TagKey, TimeSeriesDataPoint, TimeRangeState } from "@/types/analysis";

import { useListTags } from "@/client/tag/tag";
import { useGetTimeseriesTaskResults } from "@/client/task-result/task-result";
import { readTimeSeriesPoint } from "@/components/charts/timeSeries";
import {
  plotPoints,
  summarizeUnitMismatch,
  tableFields,
  toDisplayPoint,
  withMeasuredUnit,
} from "@/features/analysis/TimeSeriesView/displayPoint";
import { useMetricsConfig } from "@/hooks/useMetricsConfig";
import { formatDateTime } from "@/lib/utils/datetime";

interface UseQubitTimeseriesOptions {
  chipId: string;
  qubitId: string;
  parameter: ParameterKey;
  tag: TagKey;
  timeRange: TimeRangeState;
  enabled?: boolean;
}

/**
 * Custom hook for fetching and processing qubit time series data
 */
export function useQubitTimeseries(options: UseQubitTimeseriesOptions) {
  const { chipId, qubitId, parameter, tag, timeRange, enabled = true } = options;

  // Fetch time series data
  const {
    data: timeseriesResponse,
    isLoading,
    error,
    refetch,
  } = useGetTimeseriesTaskResults(
    {
      chip_id: chipId,
      parameter,
      tag,
      start_at: timeRange.startAt,
      end_at: timeRange.endAt,
      qid: qubitId,
    },
    {
      query: {
        enabled: Boolean(enabled && chipId && parameter && tag && qubitId),
        staleTime: 30000, // Keep data fresh for 30 seconds
      },
    },
  );

  const { qubitMetrics, isLoading: isLoadingConfig } = useMetricsConfig();
  const metricConfig = qubitMetrics.find((metric) => metric.key === parameter);

  // Points and their display unit, by the same rules as the Analysis time series.
  const { records, config } = useMemo(() => {
    const qubitData = timeseriesResponse?.data?.data?.[qubitId];
    const raw: ParameterModel[] = Array.isArray(qubitData) ? qubitData : [];
    if (metricConfig) return { records: raw, config: metricConfig };
    const measured = withMeasuredUnit(raw);
    return { records: measured.points, config: measured.config };
  }, [timeseriesResponse?.data?.data, qubitId, metricConfig]);

  const tableData = useMemo(
    (): TimeSeriesDataPoint[] =>
      records
        .map((point) => ({
          time: formatDateTime(point.calibrated_at),
          ...tableFields(toDisplayPoint(point, config)),
        }))
        .sort((a, b) => a.time.localeCompare(b.time)),
    [records, config],
  );

  const points = useMemo(() => plotPoints(records, config), [records, config]);

  const metadata = useMemo(() => {
    const plotted = records.find((point) => plotPoints([point], config).length > 0);
    return { unit: config?.unit ?? "a.u.", description: plotted?.description || "" };
  }, [records, config]);

  // A record without a value is missing from the chart for that reason, whatever its unit.
  const unitMismatch = useMemo(() => {
    const measured = records.filter((point) => readTimeSeriesPoint(point) !== null);
    return summarizeUnitMismatch([[{ [qubitId]: measured }, config]]);
  }, [records, config, qubitId]);

  return {
    data: timeseriesResponse,
    tableData,
    points,
    metadata,
    unitMismatch,
    isLoading: isLoading || isLoadingConfig,
    error,
    refetch,
  };
}

interface UseQubitParametersOptions {
  enabled?: boolean;
}

/**
 * Custom hook for fetching available parameters and tags
 * Uses useMetricsConfig for parameters (consistent with analysis views)
 */
export function useQubitParameters(options: UseQubitParametersOptions = {}) {
  const { enabled = true } = options;

  const {
    qubitMetrics,
    isLoading: isLoadingConfig,
    isError: isConfigError,
    error: configError,
  } = useMetricsConfig();

  const {
    data: tagsResponse,
    isLoading: isLoadingTags,
    error: tagsError,
  } = useListTags({
    query: { enabled },
  });

  // Extract parameter names from qubit metrics config
  const parameters = useMemo(() => {
    return qubitMetrics.map((m) => m.key);
  }, [qubitMetrics]);

  const tags = useMemo(() => {
    return tagsResponse?.data?.tags || [];
  }, [tagsResponse?.data?.tags]);

  return {
    parameters,
    tags,
    isLoading: isLoadingConfig || isLoadingTags,
    error: isConfigError ? configError : tagsError,
  };
}
