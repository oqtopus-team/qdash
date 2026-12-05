"use client";

import { useMemo, useEffect } from "react";

import { ChartLine } from "lucide-react";

import type { ParameterKey, TagKey } from "@/types/analysis";

import { useListChips } from "@/client/chip/chip";
import { useListTags } from "@/client/tag/tag";
import { useGetTimeseriesTaskResults } from "@/client/task-result/task-result";
import { PlotCard } from "@/components/charts/PlotCard";
import { DataTable } from "@/components/ui/DataTable";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { QuantumLoader } from "@/components/ui/QuantumLoader";
import { useCSVExport } from "@/hooks/useCSVExport";
import { useMetricsConfig } from "@/hooks/useMetricsConfig";
import { useTimeRange } from "@/hooks/useTimeRange";
import { useAnalysisUrlState } from "@/hooks/useUrlState";
import { useIsDarkTheme } from "@/contexts/ThemeContext";
import { chartTheme, seriesColor } from "@/lib/chartTheme";

import { summarizeUnitMismatch } from "./displayPoint";
import {
  buildAxisSeries,
  buildTableColumns,
  buildTimeSeriesLayout,
  compareTableRows,
} from "./timeSeriesData";
import { TimeSeriesParameterPanel } from "./TimeSeriesParameterPanel";
import { TimeSeriesTimeRangeControls } from "./TimeSeriesTimeRangeControls";
import { UnitMismatchNotice } from "./UnitMismatchNotice";

export function TimeSeriesView() {
  const isDark = useIsDarkTheme();
  const palette = chartTheme(isDark);
  // URL state management
  const {
    selectedChip,
    selectedParameter,
    selectedParameters,
    selectedTag,
    setSelectedChip,
    setSelectedParameter,
    setSelectedParameters,
    setSelectedTag,
    isInitialized,
  } = useAnalysisUrlState();

  // Secondary axis state (derived from URL state)
  const secondaryParameter = selectedParameters.length > 0 ? selectedParameters[0] : null;
  const showSecondaryAxis = secondaryParameter !== null;
  // Time range management with manual refresh
  const {
    timeRange,
    updateStartAt,
    updateEndAt,
    toggleStartAtLock,
    toggleEndAtLock,
    refreshTimeRange,
    getLockStatusDescription,
  } = useTimeRange({ initialDays: 7 });

  // Load metrics configuration from backend
  const {
    qubitMetrics,
    couplingMetrics,
    isLoading: isConfigLoading,
    isError: isConfigError,
  } = useMetricsConfig();

  // Available parameter options for selection (grouped by type)
  const availableParameters = useMemo(() => {
    if (qubitMetrics.length === 0 && couplingMetrics.length === 0) {
      return [];
    }

    return [
      {
        label: "1Q Metrics",
        options: qubitMetrics.map((metric) => ({
          value: metric.key,
          label: metric.title,
        })),
      },
      {
        label: "2Q Metrics",
        options: couplingMetrics.map((metric) => ({
          value: metric.key,
          label: metric.title,
        })),
      },
    ];
  }, [qubitMetrics, couplingMetrics]);

  // Get current metric configuration for selected parameter
  const currentMetricConfig = useMemo(() => {
    return (
      qubitMetrics.find((m) => m.key === selectedParameter) ||
      couplingMetrics.find((m) => m.key === selectedParameter)
    );
  }, [qubitMetrics, couplingMetrics, selectedParameter]);

  // Get secondary metric configuration
  const secondaryMetricConfig = useMemo(() => {
    if (!secondaryParameter) return null;
    return (
      qubitMetrics.find((m) => m.key === secondaryParameter) ||
      couplingMetrics.find((m) => m.key === secondaryParameter)
    );
  }, [qubitMetrics, couplingMetrics, secondaryParameter]);

  // Available parameters for secondary axis (exclude primary)
  const availableSecondaryParameters = useMemo(() => {
    if (qubitMetrics.length === 0 && couplingMetrics.length === 0) {
      return [];
    }

    return [
      {
        label: "1Q Metrics",
        options: qubitMetrics
          .filter((metric) => metric.key !== selectedParameter)
          .map((metric) => ({
            value: metric.key,
            label: metric.title,
          })),
      },
      {
        label: "2Q Metrics",
        options: couplingMetrics
          .filter((metric) => metric.key !== selectedParameter)
          .map((metric) => ({
            value: metric.key,
            label: metric.title,
          })),
      },
    ].filter((group) => group.options.length > 0);
  }, [qubitMetrics, couplingMetrics, selectedParameter]);

  // Fetch chips data for default selection
  const { data: chipsResponse } = useListChips();

  // Fetch tags
  const { data: tagsResponse, isLoading: isLoadingTags } = useListTags();

  // Set default chip when URL is initialized and no chip is selected
  useEffect(() => {
    if (
      isInitialized &&
      !selectedChip &&
      chipsResponse?.data?.chips &&
      chipsResponse.data.chips.length > 0
    ) {
      // Sort chips by installation date and select the most recent one
      const sortedChips = [...chipsResponse.data.chips].sort((a, b) => {
        const dateA = a.installed_at ? new Date(a.installed_at).getTime() : 0;
        const dateB = b.installed_at ? new Date(b.installed_at).getTime() : 0;
        return dateB - dateA;
      });
      setSelectedChip(sortedChips[0].chip_id);
    }
  }, [isInitialized, selectedChip, chipsResponse, setSelectedChip]);

  // Set default parameter when metrics load
  useEffect(() => {
    if (qubitMetrics.length === 0) return;

    // Check if current parameter is valid
    const allMetrics = [...qubitMetrics, ...couplingMetrics];
    const isCurrentValid = allMetrics.some((m) => m.key === selectedParameter);

    if (!isCurrentValid && allMetrics.length > 0) {
      // Set default: t1 if available, otherwise first metric
      const t1Metric = qubitMetrics.find((m) => m.key === "t1");
      if (t1Metric) {
        setSelectedParameter("t1");
      } else {
        setSelectedParameter(allMetrics[0].key);
      }
    }
  }, [qubitMetrics, couplingMetrics, selectedParameter, setSelectedParameter]);

  // Fetch time series data directly (Analysis page doesn't have qubitId)
  const {
    data: timeseriesResponse,
    isLoading: isLoadingTimeseries,
    error,
    refetch,
  } = useGetTimeseriesTaskResults(
    {
      chip_id: selectedChip,
      parameter: selectedParameter as ParameterKey,
      tag: (selectedTag || undefined) as TagKey,
      start_at: timeRange.startAt,
      end_at: timeRange.endAt,
    },
    {
      query: {
        enabled: Boolean(selectedChip && selectedParameter),
        staleTime: 30000, // Keep data fresh for 30 seconds
      },
    },
  );

  // Fetch secondary parameter data
  const {
    data: secondaryTimeseriesResponse,
    isLoading: isLoadingSecondary,
    error: secondaryError,
    refetch: refetchSecondary,
  } = useGetTimeseriesTaskResults(
    {
      chip_id: selectedChip,
      parameter: secondaryParameter as ParameterKey,
      tag: (selectedTag || undefined) as TagKey,
      start_at: timeRange.startAt,
      end_at: timeRange.endAt,
    },
    {
      query: {
        enabled: Boolean(selectedChip && secondaryParameter),
        staleTime: 30000,
      },
    },
  );

  // Process primary data
  // One color per QID across both axes, so a qubit keeps its color when a second metric is
  // plotted; the dashed line and diamond markers tell the axes apart.
  const qidColors = useMemo<Record<string, string>>(() => {
    const qids = new Set<string>();
    for (const response of [timeseriesResponse, secondaryTimeseriesResponse]) {
      for (const qid of Object.keys(response?.data?.data ?? {})) qids.add(qid);
    }
    const sortedQids = [...qids].sort((a, b) => parseInt(a) - parseInt(b));
    return Object.fromEntries(sortedQids.map((qid, index) => [qid, seriesColor(palette, index)]));
  }, [palette, timeseriesResponse, secondaryTimeseriesResponse]);

  const {
    tableData,
    traces: primaryTraces,
    metadata,
  } = useMemo(
    () =>
      buildAxisSeries(
        timeseriesResponse?.data?.data,
        selectedParameter,
        currentMetricConfig,
        qidColors,
        "primary",
      ),
    [timeseriesResponse, selectedParameter, currentMetricConfig, qidColors],
  );

  const {
    tableData: secondaryTableData,
    traces: secondaryTraces,
    metadata: secondaryMetadata,
  } = useMemo(
    () =>
      buildAxisSeries(
        secondaryParameter ? secondaryTimeseriesResponse?.data?.data : undefined,
        secondaryParameter ?? "",
        secondaryMetricConfig,
        qidColors,
        "secondary",
      ),
    [qidColors, secondaryTimeseriesResponse, secondaryParameter, secondaryMetricConfig],
  );

  // Combined plot data
  const plotData = useMemo(() => {
    return [...primaryTraces, ...secondaryTraces];
  }, [primaryTraces, secondaryTraces]);

  const unitMismatch = summarizeUnitMismatch([
    [timeseriesResponse?.data?.data, currentMetricConfig],
    [secondaryParameter ? secondaryTimeseriesResponse?.data?.data : null, secondaryMetricConfig],
  ]);

  // Combined table data
  const combinedTableData = useMemo(() => {
    return [...tableData, ...secondaryTableData].sort(compareTableRows);
  }, [tableData, secondaryTableData]);

  // CSV export functionality
  const { exportTimeSeriesCSV } = useCSVExport();

  // Plot layout configuration with dual-axis support
  const layout = useMemo(
    () =>
      buildTimeSeriesLayout({
        palette,
        selectedParameter,
        secondaryParameter,
        metadata,
        secondaryMetadata,
        currentMetricConfig,
        secondaryMetricConfig,
        showSecondaryAxis,
      }),
    [
      palette,
      selectedParameter,
      secondaryParameter,
      metadata,
      secondaryMetadata,
      currentMetricConfig,
      secondaryMetricConfig,
      showSecondaryAxis,
    ],
  );

  const tags = tagsResponse?.data?.tags || [];

  // Handle CSV download
  const handleDownloadCSV = () => {
    exportTimeSeriesCSV(
      tableData,
      selectedParameter as ParameterKey,
      selectedChip,
      selectedTag as TagKey,
    );
  };

  // Manual refresh handler
  const handleRefresh = () => {
    refreshTimeRange();
    refetch();
    if (secondaryParameter) {
      refetchSecondary();
    }
  };

  // Add secondary axis handler
  const handleAddSecondaryAxis = (parameter: string) => {
    setSelectedParameters([parameter]);
  };

  // Remove secondary axis handler
  const handleRemoveSecondaryAxis = () => {
    setSelectedParameters([]);
  };

  // Table columns definition (includes parameter column when dual-axis)
  // NOTE: This must be before any conditional returns to maintain hooks order
  const tableColumns = useMemo(() => buildTableColumns(showSecondaryAxis), [showSecondaryAxis]);

  // Error handling
  if (isConfigError) {
    return (
      <ErrorCard
        title="Configuration Error"
        message="Failed to load metrics configuration"
        onRetry={() => window.location.reload()}
      />
    );
  }

  if (error) {
    return (
      <ErrorCard
        title="Time Series Data Error"
        message={(error as Error)?.message || "Failed to load time series data"}
        onRetry={() => window.location.reload()}
      />
    );
  }

  if (secondaryError) {
    return (
      <ErrorCard
        title="Secondary Axis Data Error"
        message={(secondaryError as Error)?.message || "Failed to load secondary parameter data"}
        onRetry={() => window.location.reload()}
      />
    );
  }

  // Show loading state while config is loading
  if (isConfigLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <QuantumLoader size="lg" />
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 sm:gap-8">
      <TimeSeriesParameterPanel
        palette={palette}
        selectedChip={selectedChip}
        onChipSelect={setSelectedChip}
        availableParameters={availableParameters}
        availableSecondaryParameters={availableSecondaryParameters}
        currentMetricConfig={currentMetricConfig}
        secondaryMetricConfig={secondaryMetricConfig}
        onPrimaryParameterChange={(parameter) => {
          setSelectedParameter(parameter);
          // Clear secondary if it's the same as new primary
          if (secondaryParameter === parameter) {
            handleRemoveSecondaryAxis();
          }
        }}
        showSecondaryAxis={showSecondaryAxis}
        isLoadingSecondary={isLoadingSecondary}
        onAddSecondaryAxis={handleAddSecondaryAxis}
        onRemoveSecondaryAxis={handleRemoveSecondaryAxis}
        tags={tags}
        selectedTag={selectedTag}
        onTagSelect={setSelectedTag}
        isLoadingTags={isLoadingTags}
        isRefreshDisabled={isLoadingTimeseries || isLoadingTags}
        onRefresh={handleRefresh}
      >
        <TimeSeriesTimeRangeControls
          timeRange={timeRange}
          disabled={isLoadingTags}
          lockStatusDescription={getLockStatusDescription()}
          onStartAtChange={updateStartAt}
          onEndAtChange={updateEndAt}
          onToggleStartAtLock={toggleStartAtLock}
          onToggleEndAtLock={toggleEndAtLock}
        />
      </TimeSeriesParameterPanel>

      {/* Plot Area */}
      <PlotCard
        title="Time Series Plot"
        icon={<ChartLine className="w-4 h-4 text-base-content/60" aria-hidden="true" />}
        isLoading={isLoadingTimeseries || isLoadingSecondary}
        hasData={Boolean(selectedChip && selectedParameter && plotData.length > 0)}
        emptyStateMessage={
          !selectedChip || !selectedParameter
            ? "Select chip and parameters to visualize data"
            : (unitMismatch.emptyMessage ?? "No data available for the selected parameters")
        }
        plotData={plotData}
        layout={layout}
        config={{
          toImageButtonOptions: {
            format: "svg",
            filename: "time_series",
            height: 600,
            width: 800,
            scale: 2,
          },
        }}
        className="col-span-1 lg:col-span-3"
      >
        <UnitMismatchNotice message={unitMismatch.notice} />
      </PlotCard>

      {/* Data Table */}
      <DataTable
        title="Data Table"
        data={showSecondaryAxis ? combinedTableData : tableData}
        columns={tableColumns}
        searchable={true}
        searchPlaceholder="Filter by QID..."
        searchKey="qid"
        pageSize={50}
        actions={
          <button
            className="btn btn-sm btn-outline"
            onClick={handleDownloadCSV}
            disabled={(showSecondaryAxis ? combinedTableData : tableData).length === 0}
            title="Download all data as CSV"
          >
            <svg
              data-icon="inline-start"
              xmlns="http://www.w3.org/2000/svg"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="7 10 12 15 17 10" />
              <line x1="12" y1="15" x2="12" y2="3" />
            </svg>
            Download CSV
          </button>
        }
        className="col-span-1 lg:col-span-3"
        emptyMessage="Select parameters to view data table"
      />
    </div>
  );
}
