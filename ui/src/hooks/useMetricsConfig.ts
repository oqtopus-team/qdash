/**
 * Custom hook for loading metrics configuration from backend.
 *
 * This hook loads the metrics metadata (titles, units, scales) from the backend's
 * YAML configuration file. The configuration is cached indefinitely since it rarely changes.
 */

import { useMemo } from "react";

import type { QueryClient } from "@tanstack/react-query";

import { getGetMetricsConfigQueryOptions, useGetMetricsConfig } from "@/client/metrics/metrics";

/** The configuration rarely changes, so it is fetched once and kept for the whole session. */
const METRICS_CONFIG_CACHE = { staleTime: Infinity, gcTime: Infinity } as const;

interface EvaluationConfig {
  mode: "maximize" | "minimize" | "none";
}

interface ThresholdRange {
  min: number;
  max: number;
  step: number;
}

interface ThresholdConfig {
  value: number;
  range: ThresholdRange;
}

interface ColorRangeConfig {
  min: number;
  max: number;
}

interface MetricMetadata {
  title: string;
  unit: string;
  scale: number;
  description?: string;
  evaluation: EvaluationConfig;
  threshold?: ThresholdConfig;
  color_range?: ColorRangeConfig;
}

interface CdfGroup {
  id: string;
  title: string;
  unit: string;
  metrics: string[];
}

interface CdfGroupsConfig {
  qubit: CdfGroup[];
  coupling: CdfGroup[];
}

interface MetricsConfig {
  qubit_metrics: Record<string, MetricMetadata>;
  coupling_metrics: Record<string, MetricMetadata>;
  color_scale: {
    colors: string[];
  };
  cdf_groups?: CdfGroupsConfig;
}

interface CdfGroupConfig {
  id: string;
  title: string;
  unit: string;
  metrics: string[];
}

export interface MetricConfig {
  key: string;
  title: string;
  unit: string;
  scale: number;
  description?: string;
  evaluationMode: "maximize" | "minimize" | "none";
  threshold?: {
    value: number;
    range: ThresholdRange;
  };
  /** Default heatmap color range in raw (unscaled) units, when the YAML sets one. */
  colorRange?: ColorRangeConfig;
}

/**
 * Hook to load and parse metrics configuration.
 *
 * @returns Object containing:
 *   - qubitMetrics: Array of qubit metric configurations
 *   - couplingMetrics: Array of coupling metric configurations
 *   - colorScale: Color scale configuration
 *   - isLoading: Loading state
 *   - isError: Error state
 *   - error: Error object if failed
 *   - isFetching: A fetch, including a retry, is in flight
 *   - isRetryingAfterError: A retry of a failed load is in flight (isLoading is true again)
 *   - refetch: Fetches the configuration again, for example to retry after a failure
 */
export function useMetricsConfig(enabled = true) {
  const { data, isLoading, isError, error, isFetching, errorUpdateCount, refetch } =
    useGetMetricsConfig({
      query: {
        enabled,
        ...METRICS_CONFIG_CACHE,
      },
    });

  // Parse and transform config data
  const parsedConfig = useMemo(() => {
    if (!data?.data) {
      return {
        qubitMetrics: [],
        couplingMetrics: [],
        allMetrics: [],
        colorScale: { colors: [] },
        cdfGroups: { qubit: [], coupling: [] },
      };
    }

    const config = data.data as unknown as MetricsConfig;

    // Transform qubit metrics to array
    // Note: Object.entries() preserves insertion order in modern JS (ES2015+)
    const qubitMetrics: MetricConfig[] = Object.entries(config.qubit_metrics || {}).map(
      ([key, metadata]) => ({
        key,
        title: metadata.title,
        unit: metadata.unit,
        scale: metadata.scale,
        description: metadata.description,
        evaluationMode: metadata.evaluation?.mode || "none",
        threshold: metadata.threshold
          ? {
              value: metadata.threshold.value,
              range: metadata.threshold.range,
            }
          : undefined,
        colorRange: metadata.color_range,
      }),
    );

    // Transform coupling metrics to array
    const couplingMetrics: MetricConfig[] = Object.entries(config.coupling_metrics || {}).map(
      ([key, metadata]) => ({
        key,
        title: metadata.title,
        unit: metadata.unit,
        scale: metadata.scale,
        description: metadata.description,
        evaluationMode: metadata.evaluation?.mode || "none",
        threshold: metadata.threshold
          ? {
              value: metadata.threshold.value,
              range: metadata.threshold.range,
            }
          : undefined,
        colorRange: metadata.color_range,
      }),
    );

    // Combined metrics for histogram view (all metrics with thresholds)
    const allMetrics = [...qubitMetrics, ...couplingMetrics];

    // Parse CDF groups
    const cdfGroups: { qubit: CdfGroupConfig[]; coupling: CdfGroupConfig[] } = {
      qubit: config.cdf_groups?.qubit || [],
      coupling: config.cdf_groups?.coupling || [],
    };

    return {
      qubitMetrics,
      couplingMetrics,
      allMetrics,
      colorScale: config.color_scale || { colors: [] },
      cdfGroups,
    };
  }, [data]);

  return {
    ...parsedConfig,
    isLoading,
    isError,
    error,
    isFetching,
    isRetryingAfterError: isLoading && errorUpdateCount > 0,
    refetch,
  };
}

/** Fills the cache `useMetricsConfig` reads, for a route loader to start before the page. */
export function prefetchMetricsConfig(queryClient: QueryClient): Promise<void> {
  return queryClient.prefetchQuery(
    getGetMetricsConfigQueryOptions({ query: METRICS_CONFIG_CACHE }),
  );
}
