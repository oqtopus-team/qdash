import { useEffect, useMemo, useRef, useState } from "react";

import { RefreshCw } from "lucide-react";

import { CouplingMetricsGrid } from "./CouplingMetricsGrid";
import { MetricsCdfChart } from "./MetricsCdfChart";
import { MetricsPdfDownloadButton } from "./MetricsPdfDownloadButton";
import { MetricsYamlDownloadButton } from "./MetricsYamlDownloadButton";
import { MetricsStatsCards, useMetricStats } from "./MetricsStatsCards";
import { QubitMetricsCanvas } from "./QubitMetricsCanvas";
import { QubitMetricsGrid } from "./QubitMetricsGrid";
import { useQubitMetricsRenderer } from "./useQubitMetricsRenderer";
import { ColorRangeSlider } from "@/components/ui/ColorRangeSlider";
import { LinearGauge } from "@/components/ui/LinearGauge";

import { useListChips, useGetChip } from "@/client/chip/chip";
import { useGetChipMetrics } from "@/client/metrics/metrics";
import { QuantumLoader } from "@/components/ui/QuantumLoader";
import { ChipSelector } from "@/components/selectors/ChipSelector";
import { CooldownSelector } from "@/components/selectors/CooldownSelector";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { TimeRangeSelector } from "@/components/ui/TimeRangeSelector";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { useMetricsConfig } from "@/hooks/useMetricsConfig";
import { useMetricsQueryParams } from "@/hooks/useMetricsQueryParams";
import { useMetricsUrlState } from "@/hooks/url-state";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { RefreshErrorAlert } from "@/components/ui/RefreshErrorAlert";
import {
  getStoredColorRanges,
  resolveMetricColorRange,
  setStoredColorRanges,
  type StoredColorRanges,
} from "@/lib/metricColorRanges";
import type { ColorRange } from "@/lib/utils/color-scale";
import { dateToDateTimeLocal } from "@/lib/utils/datetime";
import { PageFiltersBar } from "@/components/ui/PageFiltersBar";
import { Combobox } from "@/components/ui/Combobox";
import type { SelectOptionGroup } from "@/components/ui/selectOptions";
import { chipTopologyId } from "@/hooks/useTopologyConfig";

type MetricOption = {
  value: string;
  label: string;
};

const STORAGE_KEY_QUBIT = "qdash:metrics:qubit:metric";
const STORAGE_KEY_COUPLING = "qdash:metrics:coupling:metric";

const saveToLocalStorage = (key: string, value: string) => {
  try {
    if (localStorage.getItem(key) === value) return;
    localStorage.setItem(key, value);
  } catch (error) {
    console.warn("Failed to save to localStorage:", key, error);
  }
};

const getFromLocalStorage = (key: string): string | null => {
  try {
    return localStorage.getItem(key);
  } catch (error) {
    console.warn("Failed to read from localStorage:", key, error);
    return null;
  }
};

/**
 * Chip metrics dashboard showing qubit/coupling metric grids, CDF chart, and export options
 */
export function MetricsPageContent() {
  const {
    selectedChip,
    selectionMode,
    metricType,
    selectedMetric,
    startDate,
    endDate,
    setSelectedChip,
    setSelectionMode,
    setMetricType,
    setSelectedMetric,
    setStartDate,
    setEndDate,
    setQuickRange,
  } = useMetricsUrlState();
  const [gridSize, setGridSize] = useState<number>(8);
  const [qubitRenderer, setQubitRenderer] = useQubitMetricsRenderer();

  // Load metrics configuration from backend
  const {
    qubitMetrics,
    couplingMetrics,
    colorScale,
    cdfGroups,
    isLoading: isConfigLoading,
    isError: isConfigError,
    isFetching: isConfigFetching,
    isRetryingAfterError: isConfigRetrying,
    refetch: refetchConfig,
  } = useMetricsConfig();

  // Select appropriate metrics config based on type
  const metricsConfig = metricType === "qubit" ? qubitMetrics : couplingMetrics;

  const { data: chipsData, isLoading: isChipsLoading } = useListChips();
  const { data: chipData } = useGetChip(selectedChip, { query: { enabled: !!selectedChip } });

  // Get topology ID from chip data
  // Empty until the chip is known, so the default topology is not fetched first.
  const topologyId = chipTopologyId(chipData?.data);

  // Set default chip when data loads
  useEffect(() => {
    if (!selectedChip && chipsData?.data?.chips && chipsData.data.chips.length > 0) {
      const sortedChips = [...chipsData.data.chips].sort((a, b) => {
        const dateA = a.installed_at ? new Date(a.installed_at).getTime() : 0;
        const dateB = b.installed_at ? new Date(b.installed_at).getTime() : 0;
        return dateB - dateA;
      });
      setSelectedChip(sortedChips[0].chip_id);
    }
  }, [selectedChip, chipsData, setSelectedChip]);

  // Calculate grid size from chip data
  useEffect(() => {
    if (chipData?.data?.size) {
      setGridSize(Math.sqrt(chipData.data.size));
    }
  }, [chipData?.data?.size]);

  const { queryParams: metricsQueryParams, canFetch } = useMetricsQueryParams({
    selectionMode,
    startDate,
    endDate,
    selectedChip,
  });

  // The query key carries the chip and the time range, so another scope never shows this data.
  // A failed background refetch keeps the last data of the same scope on screen.
  const { data, isLoading, isError, isFetching, errorUpdateCount, refetch } = useGetChipMetrics(
    selectedChip,
    metricsQueryParams,
    {
      query: {
        enabled: canFetch,
        staleTime: 30000,
      },
    },
  );

  // Get color scale as hex values for inline styles
  const hexColors = useMemo(() => {
    if (!colorScale.colors || colorScale.colors.length === 0) {
      // Fallback to default Viridis-like colors
      return [
        "#440154", // Dark purple
        "#31688e", // Blue
        "#35b779", // Green
        "#fde724", // Yellow
      ];
    }
    return colorScale.colors;
  }, [colorScale]);

  const currentMetricConfig = useMemo(
    () => metricsConfig.find((m) => m.key === selectedMetric),
    [metricsConfig, selectedMetric],
  );

  // Per-metric color range overrides, shared with the dashboard and remembered per chip.
  const [colorRangeOverrides, setColorRangeOverrides] = useState<StoredColorRanges>({});
  useEffect(() => {
    setColorRangeOverrides(getStoredColorRanges(selectedChip));
  }, [selectedChip]);
  const updateColorRange = (metricKey: string, range: ColorRange | null) => {
    const next = { ...colorRangeOverrides };
    if (range) next[metricKey] = range;
    else delete next[metricKey];
    setStoredColorRanges(selectedChip, next);
    setColorRangeOverrides(next);
  };

  // Check if current metric supports best mode
  const isBestModeSupported = useMemo(
    () => currentMetricConfig?.evaluationMode !== "none",
    [currentMetricConfig],
  );

  // Auto-switch to latest mode when metric doesn't support best mode
  useEffect(() => {
    if (!isBestModeSupported && selectionMode === "best") {
      setSelectionMode("latest");
    }
  }, [isBestModeSupported, selectionMode, setSelectionMode]);

  const selectedMetricRef = useRef(selectedMetric);
  useEffect(() => {
    selectedMetricRef.current = selectedMetric;
  });

  // Save current metric selection to localStorage when it changes
  useEffect(() => {
    if (isConfigLoading) return;
    if (metricType === "qubit" && qubitMetrics.some((m) => m.key === selectedMetric)) {
      saveToLocalStorage(STORAGE_KEY_QUBIT, selectedMetric);
    } else if (metricType === "coupling" && couplingMetrics.some((m) => m.key === selectedMetric)) {
      saveToLocalStorage(STORAGE_KEY_COUPLING, selectedMetric);
    }
  }, [selectedMetric, metricType, qubitMetrics, couplingMetrics, isConfigLoading]);

  // Restore metric from localStorage when metric type changes and current metric is invalid
  useEffect(() => {
    if (isConfigLoading) return;
    const metrics = metricType === "qubit" ? qubitMetrics : couplingMetrics;
    if (metrics.length === 0) return;
    if (metrics.some((m) => m.key === selectedMetricRef.current)) return;
    const key = metricType === "qubit" ? STORAGE_KEY_QUBIT : STORAGE_KEY_COUPLING;
    const defaultMetric =
      metricType === "qubit" ? "t1" : (couplingMetrics[0]?.key ?? "zx90_gate_fidelity");
    const saved = getFromLocalStorage(key);
    setSelectedMetric(saved && metrics.some((m) => m.key === saved) ? saved : defaultMetric);
  }, [metricType, qubitMetrics, couplingMetrics, isConfigLoading, setSelectedMetric]);

  const metricOptions: MetricOption[] = useMemo(
    () =>
      metricsConfig.map((metric) => ({
        value: metric.key,
        label: metric.title,
      })),
    [metricsConfig],
  );

  const groupedMetricOptions: SelectOptionGroup[] = useMemo(
    () => [
      {
        label: metricType === "qubit" ? "Qubit Metrics" : "Coupling Metrics",
        options: metricOptions,
      },
    ],
    [metricOptions, metricType],
  );

  // Process metric data
  const metricData = useMemo(() => {
    if (!data?.data || !currentMetricConfig) return null;

    const metricsSource =
      metricType === "qubit" ? data.data.qubit_metrics : data.data.coupling_metrics;

    if (!metricsSource) return null;

    const rawData = metricsSource[currentMetricConfig.key as keyof typeof metricsSource];

    if (!rawData) return null;

    // Convert keys and apply scale, preserving metadata
    const scaledData: {
      [key: string]: {
        value: number | null;
        task_id?: string | null;
        execution_id?: string | null;
        stddev?: number | null;
      };
    } = {};
    Object.entries(rawData).forEach(([key, metricValue]) => {
      // Use simple numeric format for qubit metrics (e.g., "0", "1"), keep "0-1" format for coupling
      const formattedKey =
        metricType === "qubit"
          ? key.startsWith("Q")
            ? String(parseInt(key.slice(1), 10))
            : String(parseInt(key, 10))
          : key;
      const value = metricValue?.value;
      const stddev = metricValue?.stddev;
      scaledData[formattedKey] = {
        value:
          value !== null && value !== undefined && typeof value === "number"
            ? value * currentMetricConfig.scale
            : null,
        task_id: metricValue?.task_id,
        execution_id: metricValue?.execution_id,
        stddev:
          stddev !== null && stddev !== undefined && typeof stddev === "number"
            ? stddev * currentMetricConfig.scale
            : null,
      };
    });

    return scaledData;
  }, [data, currentMetricConfig, metricType]);

  const colorRange = useMemo(
    () =>
      currentMetricConfig
        ? resolveMetricColorRange(
            Object.values(metricData ?? {}).map((v) => v.value),
            currentMetricConfig.colorRange,
            currentMetricConfig.scale,
            colorRangeOverrides[currentMetricConfig.key],
          )
        : null,
    [metricData, currentMetricConfig, colorRangeOverrides],
  );
  const gridColorScale = useMemo(
    () => ({
      min: colorRange?.effective.min ?? 0,
      max: colorRange?.effective.max ?? 0,
      colors: hexColors,
    }),
    [colorRange, hexColors],
  );

  // Process all metrics data for CDF groups
  const allMetricsData = useMemo(() => {
    if (!data?.data) return {};

    const metricsSource =
      metricType === "qubit" ? data.data.qubit_metrics : data.data.coupling_metrics;

    if (!metricsSource) return {};

    const result: Record<string, { [key: string]: { value: number | null } }> = {};

    const configList = metricType === "qubit" ? qubitMetrics : couplingMetrics;

    configList.forEach((metricConfig) => {
      const rawData = metricsSource[metricConfig.key as keyof typeof metricsSource];
      if (!rawData) return;

      const scaledData: { [key: string]: { value: number | null } } = {};
      Object.entries(rawData).forEach(([key, metricValue]) => {
        const formattedKey =
          metricType === "qubit"
            ? key.startsWith("Q")
              ? String(parseInt(key.slice(1), 10))
              : String(parseInt(key, 10))
            : key;
        const value = metricValue?.value;
        scaledData[formattedKey] = {
          value:
            value !== null && value !== undefined && typeof value === "number"
              ? value * metricConfig.scale
              : null,
        };
      });
      result[metricConfig.key] = scaledData;
    });

    return result;
  }, [data, metricType, qubitMetrics, couplingMetrics]);

  // Get CDF group that contains the selected metric
  const currentCdfGroup = useMemo(() => {
    const groups = metricType === "qubit" ? cdfGroups.qubit : cdfGroups.coupling;
    return groups.find((group) => group.metrics.includes(selectedMetric)) || null;
  }, [metricType, cdfGroups, selectedMetric]);

  // Retrying a failed first load puts a query back to pending; keep its error in place with the
  // retry disabled instead of swapping it for the initial loading state.
  const isMetricsRetrying = isLoading && errorUpdateCount > 0;

  // Show skeleton during initial loading
  if ((isConfigLoading && !isConfigRetrying) || isChipsLoading) {
    return <MetricsPageSkeleton />;
  }

  return (
    <PageContainer>
      <div className="h-full flex flex-col space-y-3 md:space-y-4">
        {/* Header Section */}
        <div className="flex flex-col gap-3 md:gap-4">
          <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
            <PageHeader
              title="Metrics"
              description="Qubit and coupling performance metrics"
              className="mb-0"
            />
            <div className="flex items-start gap-2">
              <MetricsYamlDownloadButton
                chipId={selectedChip}
                metricData={metricData}
                metricConfig={currentMetricConfig}
                selectionMode={selectionMode}
                timeRange={`${startDate}..${endDate}`}
                disabled={!selectedChip || isLoading}
              />
              <MetricsPdfDownloadButton
                chipId={selectedChip}
                startAt={metricsQueryParams.start_at}
                endAt={metricsQueryParams.end_at}
                selectionMode={selectionMode}
                disabled={!selectedChip || isLoading}
              />
            </div>
          </div>

          <ViewSwitch
            ariaLabel="Metric target"
            value={metricType}
            onValueChange={setMetricType}
            items={[
              { value: "qubit", label: "Qubit" },
              { value: "coupling", label: "Coupling" },
            ]}
          />

          <section
            aria-labelledby="metrics-data-scope"
            className="rounded-[var(--radius-box)] border border-base-300 bg-base-200/45 p-3 sm:p-4"
          >
            <h2 id="metrics-data-scope" className="mb-3 text-xs font-medium text-base-content/55">
              Data scope
            </h2>
            <div className="flex flex-col gap-4">
              <PageFiltersBar className="gap-3">
                <PageFiltersBar.Group className="gap-3">
                  <PageFiltersBar.Item label="Chip" className="sm:w-64">
                    <ChipSelector selectedChip={selectedChip} onChipSelect={setSelectedChip} />
                  </PageFiltersBar.Item>

                  <PageFiltersBar.Item
                    label="Cooldown"
                    className="sm:w-56 [&:not(:has(.cooldown-selector-control))]:hidden"
                  >
                    <CooldownSelector
                      chipId={selectedChip}
                      onPick={(cd) => {
                        setStartDate(dateToDateTimeLocal(new Date(cd.started_at)));
                        setEndDate(
                          dateToDateTimeLocal(cd.ended_at ? new Date(cd.ended_at) : new Date()),
                        );
                      }}
                    />
                  </PageFiltersBar.Item>

                  <PageFiltersBar.Item label="Metric">
                    <Combobox
                      className="sm:w-64"
                      options={groupedMetricOptions}
                      value={selectedMetric || null}
                      onValueChange={(metric) => {
                        if (metric) setSelectedMetric(metric);
                      }}
                      placeholder="Select a metric"
                      aria-label="Metric"
                    />
                  </PageFiltersBar.Item>
                </PageFiltersBar.Group>

                <PageFiltersBar.Group position="end" className="items-start sm:items-end">
                  <PageFiltersBar.Item label="Value selection">
                    <div className="join overflow-hidden rounded-lg">
                      <button
                        type="button"
                        aria-pressed={selectionMode === "latest"}
                        className={`join-item btn ${selectionMode === "latest" ? "btn-primary" : ""}`}
                        onClick={() => setSelectionMode("latest")}
                      >
                        Latest
                      </button>
                      <button
                        type="button"
                        aria-pressed={selectionMode === "best"}
                        className={`join-item btn ${selectionMode === "best" ? "btn-primary" : ""}`}
                        onClick={() => setSelectionMode("best")}
                        disabled={!isBestModeSupported}
                        title={
                          !isBestModeSupported
                            ? "Best mode not available for this metric"
                            : "Show best values within time range"
                        }
                      >
                        Best
                      </button>
                      <button
                        type="button"
                        aria-pressed={selectionMode === "average"}
                        className={`join-item btn ${selectionMode === "average" ? "btn-primary" : ""}`}
                        onClick={() => setSelectionMode("average")}
                        title="Show average values within time range"
                      >
                        Average
                      </button>
                    </div>
                  </PageFiltersBar.Item>
                </PageFiltersBar.Group>
              </PageFiltersBar>

              <div className="border-t border-base-300 pt-3">
                <TimeRangeSelector
                  collapsible
                  startDate={startDate}
                  endDate={endDate}
                  onStartDateChange={setStartDate}
                  onEndDateChange={setEndDate}
                  onQuickRange={setQuickRange}
                />
              </div>
            </div>
          </section>
        </div>

        {/* Metrics Grid */}
        {isConfigError || isConfigRetrying ? (
          <ErrorCard
            title="Could not load the metrics configuration"
            message="Metric names, units and scales come from the server. Try loading them again."
            onRetry={() => void refetchConfig()}
            retrying={isConfigFetching}
          />
        ) : !selectedChip ? (
          <EmptyState
            title="No chip selected"
            description="Select a chip from the dropdown above to view metrics"
            emoji="microchip"
            size="lg"
          />
        ) : isLoading && !isMetricsRetrying ? (
          <div className="flex items-center justify-center h-96">
            <QuantumLoader size="lg" showLabel label="Loading metrics data..." />
          </div>
        ) : (isError || isMetricsRetrying) && !data ? (
          <ErrorCard
            title="Could not load metrics data"
            message="The request for this chip and time range failed. Try again."
            onRetry={() => void refetch()}
            retrying={isFetching}
          />
        ) : currentMetricConfig ? (
          <>
            {isError && (
              <RefreshErrorAlert
                message="Could not refresh metrics data. The values below may be out of date."
                onRetry={() => void refetch()}
                retrying={isFetching}
              />
            )}

            {/* Metric Title */}
            <div className="flex items-center gap-3">
              <h2 className="text-sm font-medium">{currentMetricConfig.title}</h2>
              <span className="badge badge-outline badge-sm">{currentMetricConfig.unit}</span>
              {isFetching && (
                <span className="inline-flex items-center gap-1 text-xs text-base-content/60">
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Refreshing
                </span>
              )}
            </div>

            {/* Stats Summary Cards */}
            <MetricsStatsCards
              metricData={metricData}
              title={currentMetricConfig.title}
              unit={currentMetricConfig.unit}
              gridSize={gridSize}
              metricType={metricType}
            />

            {/* CDF Chart + Coverage Progress */}
            {currentCdfGroup && (
              <CdfWithCoverage
                currentCdfGroup={currentCdfGroup}
                metricsConfig={metricsConfig}
                allMetricsData={allMetricsData}
                metricData={metricData}
                gridSize={gridSize}
                metricType={metricType}
              />
            )}

            {/* Color range */}
            {colorRange && (
              <ColorRangeSlider
                bounds={colorRange.bounds}
                value={colorRange.effective}
                isOverridden={colorRange.isOverridden}
                unit={currentMetricConfig.unit}
                colors={hexColors}
                onChange={(range) => updateColorRange(currentMetricConfig.key, range)}
                onReset={() => updateColorRange(currentMetricConfig.key, null)}
              />
            )}

            {/* Metric Grid */}
            {metricType === "qubit" ? (
              <>
                <ViewSwitch
                  ariaLabel="Qubit chip renderer"
                  size="sm"
                  className="mt-2"
                  value={qubitRenderer}
                  onValueChange={setQubitRenderer}
                  items={[
                    { value: "grid", label: "Grid" },
                    { value: "canvas", label: "Canvas (Beta)" },
                  ]}
                />
                {qubitRenderer === "canvas" ? (
                  <QubitMetricsCanvas
                    metricData={metricData}
                    title={currentMetricConfig.title}
                    metricKey={currentMetricConfig.key}
                    unit={currentMetricConfig.unit}
                    scale={currentMetricConfig.scale}
                    colorScale={gridColorScale}
                    gridSize={gridSize}
                    chipId={selectedChip}
                    topologyId={topologyId}
                    selectedDate="latest"
                    startAt={metricsQueryParams.start_at}
                    endAt={metricsQueryParams.end_at}
                  />
                ) : (
                  <QubitMetricsGrid
                    metricData={metricData}
                    title={currentMetricConfig.title}
                    metricKey={currentMetricConfig.key}
                    unit={currentMetricConfig.unit}
                    scale={currentMetricConfig.scale}
                    colorScale={gridColorScale}
                    gridSize={gridSize}
                    chipId={selectedChip}
                    topologyId={topologyId}
                    selectedDate="latest"
                    startAt={metricsQueryParams.start_at}
                    endAt={metricsQueryParams.end_at}
                  />
                )}
              </>
            ) : (
              <CouplingMetricsGrid
                metricData={metricData}
                title={currentMetricConfig.title}
                metricKey={currentMetricConfig.key}
                unit={currentMetricConfig.unit}
                scale={currentMetricConfig.scale}
                colorScale={gridColorScale}
                gridSize={gridSize}
                chipId={selectedChip}
                topologyId={topologyId}
                selectedDate="latest"
                startAt={metricsQueryParams.start_at}
                endAt={metricsQueryParams.end_at}
              />
            )}
          </>
        ) : (
          <EmptyState
            title="No metric selected"
            description="Select a metric from the dropdown to display data"
            emoji="chart-bar"
            size="lg"
          />
        )}
      </div>
    </PageContainer>
  );
}

// CDF Chart with Coverage Progress side by side
interface CdfWithCoverageProps {
  currentCdfGroup: {
    title: string;
    unit: string;
    metrics: string[];
  };
  metricsConfig: { key: string; title: string }[];
  allMetricsData: Record<string, { [key: string]: { value: number | null } } | null>;
  metricData: { [key: string]: { value: number | null } } | null;
  gridSize: number;
  metricType: "qubit" | "coupling";
}

function CdfWithCoverage({
  currentCdfGroup,
  metricsConfig,
  allMetricsData,
  metricData,
  gridSize,
  metricType,
}: CdfWithCoverageProps) {
  const stats = useMetricStats(metricData, gridSize, metricType);
  // A stable array, so the memoized chart redraws only when its group or data changes.
  const cdfMetricsData = useMemo(
    () =>
      currentCdfGroup.metrics.flatMap((metricKey) => {
        const config = metricsConfig.find((m) => m.key === metricKey);
        return config
          ? [{ key: metricKey, title: config.title, data: allMetricsData[metricKey] || null }]
          : [];
      }),
    [currentCdfGroup.metrics, metricsConfig, allMetricsData],
  );

  return (
    <div className="space-y-2">
      {/* Linear Gauge for Coverage */}
      <Card variant="compact" padding="sm">
        <LinearGauge value={stats.coverage} current={stats.withData} total={stats.total} />
      </Card>

      {/* CDF Chart */}
      <MetricsCdfChart
        metricsData={cdfMetricsData}
        groupTitle={currentCdfGroup.title}
        unit={currentCdfGroup.unit}
      />
    </div>
  );
}
