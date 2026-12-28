import { useEffect, useMemo, useRef, useState } from "react";

import { ChevronDown } from "lucide-react";

import { useListChips, useGetChip } from "@/client/chip/chip";
import { useListCooldowns } from "@/client/cooldown/cooldown";
import { useGetChipMetrics } from "@/client/metrics/metrics";
import { ChipRendererSwitch } from "@/components/canvas/ChipRendererSwitch";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { QuantumLoader } from "@/components/ui/QuantumLoader";
import { RefreshErrorAlert } from "@/components/ui/RefreshErrorAlert";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { useChipGridRenderer } from "@/hooks/useChipGridRenderer";
import { useMetricsConfig, type MetricConfig } from "@/hooks/useMetricsConfig";
import { useMetricsQueryParams } from "@/hooks/useMetricsQueryParams";
import { useOverviewUrlState } from "@/hooks/url-state";
import {
  getStoredColorRanges,
  setStoredColorRanges,
  type StoredColorRanges,
} from "@/lib/metricColorRanges";
import type { ColorRange } from "@/lib/utils/color-scale";
import { dateToDateTimeLocal } from "@/lib/utils/datetime";
import { chipTopologyId } from "@/hooks/useTopologyConfig";

import { OverviewSummaryTable } from "./OverviewSummaryTable";
import { OverviewTargetForumDialog } from "./OverviewTargetForumDialog";
import { OverviewDataScopeSection } from "./OverviewDataScopeSection";
import { OverviewMetricModal } from "./OverviewMetricModal";
import { OverviewMetricsCard } from "./OverviewMetricsCard";
import { OverviewForumTopicsCard } from "./OverviewForumTopicsCard";
import { coverageOf, scaleData, type MetricMap, type MetricValueLike } from "./overviewMetricData";
import { useOverviewAnnotations } from "./useOverviewAnnotations";

const FALLBACK_COLORS = ["#440154", "#31688e", "#35b779", "#fde724"];

/**
 * Chip overview page summarizing qubit/coupling metrics and forum activity for a cooldown
 */
export function OverviewPageContent() {
  const {
    selectedChip,
    selectionMode,
    startDate,
    endDate,
    hasUrlRange,
    setSelectedChip,
    setSelectionMode,
    setStartDate,
    setEndDate,
    setQuickRange,
  } = useOverviewUrlState();
  const honorUrlRangeRef = useRef(hasUrlRange);
  const [renderer, setRenderer] = useChipGridRenderer();

  const {
    qubitMetrics,
    couplingMetrics,
    colorScale,
    isLoading: isConfigLoading,
    isError: isConfigError,
    isFetching: isConfigFetching,
    isRetryingAfterError: isConfigRetrying,
    refetch: refetchConfig,
  } = useMetricsConfig();

  const { data: chipsData, isLoading: isChipsLoading } = useListChips();
  const { data: chipData } = useGetChip(selectedChip, { query: { enabled: !!selectedChip } });
  const { data: cooldownsData } = useListCooldowns(
    { chip_id: selectedChip || undefined },
    { query: { enabled: !!selectedChip, staleTime: 30_000 } },
  );

  // Empty until the chip is known, so the default topology is not fetched first.
  const topologyId = chipTopologyId(chipData?.data);
  const currentCooldownId = chipData?.data?.current_cooldown_id ?? null;
  const cooldowns = cooldownsData?.data?.cooldowns ?? [];
  const activeCooldown =
    cooldowns.find((cooldown) => cooldown.cooldown_id === currentCooldownId) ?? null;

  const qubitCount = chipData?.data?.size ?? 64;
  const [selectedCooldownId, setSelectedCooldownId] = useState<string | null>(null);
  const [hasInitializedCooldownSelection, setHasInitializedCooldownSelection] = useState(false);
  const forumCooldownId = selectedCooldownId ?? activeCooldown?.cooldown_id ?? null;

  // Default chip
  useEffect(() => {
    if (!selectedChip && chipsData?.data?.chips && chipsData.data.chips.length > 0) {
      const sorted = [...chipsData.data.chips].sort((a, b) => {
        const da = a.installed_at ? new Date(a.installed_at).getTime() : 0;
        const db = b.installed_at ? new Date(b.installed_at).getTime() : 0;
        return db - da;
      });
      setSelectedChip(sorted[0].chip_id);
    }
  }, [selectedChip, chipsData, setSelectedChip]);

  useEffect(() => {
    setHasInitializedCooldownSelection(false);
  }, [selectedChip]);

  useEffect(() => {
    if (hasInitializedCooldownSelection) return;
    if (!currentCooldownId || !activeCooldown) return;
    if (honorUrlRangeRef.current) {
      honorUrlRangeRef.current = false;
      const matchesStart = startDate === dateToDateTimeLocal(new Date(activeCooldown.started_at));
      const matchesRange = activeCooldown.ended_at
        ? matchesStart && endDate === dateToDateTimeLocal(new Date(activeCooldown.ended_at))
        : matchesStart;
      if (matchesRange) {
        setSelectedCooldownId(currentCooldownId);
      }
      setHasInitializedCooldownSelection(true);
      return;
    }
    setSelectedCooldownId(currentCooldownId);
    setStartDate(dateToDateTimeLocal(new Date(activeCooldown.started_at)));
    setEndDate(
      dateToDateTimeLocal(activeCooldown.ended_at ? new Date(activeCooldown.ended_at) : new Date()),
    );
    setHasInitializedCooldownSelection(true);
  }, [
    activeCooldown,
    currentCooldownId,
    endDate,
    hasInitializedCooldownSelection,
    setEndDate,
    setStartDate,
    startDate,
  ]);

  const { queryParams, canFetch } = useMetricsQueryParams({
    selectionMode,
    startDate,
    endDate,
    selectedChip,
  });

  // The query key carries the chip, value selection and time range, so another scope never shows
  // this data. A failed background refetch keeps the last data of the same scope on screen.
  const { data, isLoading, isError, isFetching, errorUpdateCount, refetch } = useGetChipMetrics(
    selectedChip,
    queryParams,
    { query: { enabled: canFetch, staleTime: 30000 } },
  );
  // Retrying a failed first load puts a query back to pending; keep its error in place with the
  // retry disabled instead of swapping it for the initial loading state.
  const isMetricsRetrying = isLoading && errorUpdateCount > 0;

  const colors = useMemo(
    () => (colorScale.colors && colorScale.colors.length > 0 ? colorScale.colors : FALLBACK_COLORS),
    [colorScale],
  );

  // Per-metric color range overrides, remembered per chip in this browser.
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

  // Pre-scale all metric data once
  const qubitMetricData = useMemo(() => {
    const result: Record<string, MetricMap | null> = {};
    const src = (data?.data?.qubit_metrics ?? {}) as Record<
      string,
      { [key: string]: MetricValueLike }
    >;
    qubitMetrics.forEach((m) => {
      // Backend uses qubit_frequency for the bare_frequency config key
      const schemaKey = m.key === "bare_frequency" ? "qubit_frequency" : m.key;
      result[m.key] = scaleData(src[schemaKey], m.scale, "qubit");
    });
    return result;
  }, [data, qubitMetrics]);

  const couplingMetricData = useMemo(() => {
    const result: Record<string, MetricMap | null> = {};
    const src = (data?.data?.coupling_metrics ?? {}) as Record<
      string,
      { [key: string]: MetricValueLike }
    >;
    couplingMetrics.forEach((m) => {
      result[m.key] = scaleData(src[m.key], m.scale, "coupling");
    });
    return result;
  }, [data, couplingMetrics]);

  const annotations = useOverviewAnnotations({
    selectedChip,
    forumCooldownId,
    couplingMetricData,
  });

  const [inspectedMetric, setInspectedMetric] = useState<{
    targetId: string;
    metric: MetricConfig;
  } | null>(null);
  const [forumTargetId, setForumTargetId] = useState<string | null>(null);
  const [couplingDirection, setCouplingDirection] = useState<"forward" | "reverse">("forward");
  const [showForumTopics, setShowForumTopics] = useState(false);
  const [showEmptyQubitMetrics, setShowEmptyQubitMetrics] = useState(false);
  const [showEmptyCouplingMetrics, setShowEmptyCouplingMetrics] = useState(false);
  const isReverseCouplingDirection = couplingDirection === "reverse";
  const toggleCouplingDirection = () =>
    setCouplingDirection(isReverseCouplingDirection ? "forward" : "reverse");
  const openMetric = (targetId: string, metric: MetricConfig) =>
    setInspectedMetric({ targetId, metric });

  // Summary table rows
  const summaryRows = useMemo(() => {
    const qubitRows = qubitMetrics.map((m) => ({
      key: m.key,
      title: m.title,
      unit: m.unit,
      type: "Qubit" as const,
      data: qubitMetricData[m.key] ?? null,
      expectedTotal: qubitCount,
    }));
    const couplingRows = couplingMetrics.map((m) => {
      const d = couplingMetricData[m.key];
      return {
        key: m.key,
        title: m.title,
        unit: m.unit,
        type: "Coupling" as const,
        data: d ?? null,
        expectedTotal: d ? Object.keys(d).length : 0,
      };
    });
    return [...qubitRows, ...couplingRows];
  }, [qubitMetrics, couplingMetrics, qubitMetricData, couplingMetricData, qubitCount]);

  const metricsWithData = useMemo(
    () =>
      summaryRows.filter((row) =>
        Object.values(row.data ?? {}).some(
          (metric) => metric.value !== null && metric.value !== undefined,
        ),
      ).length,
    [summaryRows],
  );
  const emptyMetricCount = summaryRows.length - metricsWithData;
  const emptyQubitMetricCount = qubitMetrics.filter(
    (metric) => coverageOf(qubitMetricData[metric.key], qubitCount).current === 0,
  ).length;
  const emptyCouplingMetricCount = couplingMetrics.filter((metric) => {
    const metricData = couplingMetricData[metric.key];
    return coverageOf(metricData, metricData ? Object.keys(metricData).length : 0).current === 0;
  }).length;

  if ((isConfigLoading && !isConfigRetrying) || isChipsLoading) {
    return <MetricsPageSkeleton />;
  }

  return (
    <PageContainer>
      <div className="h-full flex flex-col gap-4 md:gap-6">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
          <PageHeader
            title="Overview"
            description="Every metric of the selected chip on one page"
            className="mb-0"
          />
          <ChipRendererSwitch
            value={renderer}
            onValueChange={setRenderer}
            ariaLabel="Overview chip renderer"
            className="shrink-0"
          />
        </div>

        <OverviewDataScopeSection
          selectedChip={selectedChip}
          selectedCooldownId={selectedCooldownId}
          selectionMode={selectionMode}
          startDate={startDate}
          endDate={endDate}
          onChipSelect={(chipId) => {
            setSelectedCooldownId(null);
            setHasInitializedCooldownSelection(false);
            honorUrlRangeRef.current = false;
            setSelectedChip(chipId);
          }}
          onCooldownPick={(cd) => {
            setSelectedCooldownId(cd.cooldown_id);
            setHasInitializedCooldownSelection(true);
            setStartDate(dateToDateTimeLocal(new Date(cd.started_at)));
            setEndDate(dateToDateTimeLocal(cd.ended_at ? new Date(cd.ended_at) : new Date()));
          }}
          onSelectionModeChange={setSelectionMode}
          onStartDateChange={(value) => {
            setSelectedCooldownId(null);
            setHasInitializedCooldownSelection(true);
            setStartDate(value);
          }}
          onEndDateChange={(value) => {
            setSelectedCooldownId(null);
            setHasInitializedCooldownSelection(true);
            setEndDate(value);
          }}
          onQuickRange={(range) => {
            setSelectedCooldownId(null);
            setHasInitializedCooldownSelection(true);
            setQuickRange(range);
          }}
        />

        {/* Body */}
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
            description="Select a chip from the dropdown above to view the overview"
            emoji="microchip"
            size="lg"
          />
        ) : isLoading && !isMetricsRetrying ? (
          <div className="flex items-center justify-center h-96">
            <QuantumLoader size="lg" showLabel label="Loading overview…" />
          </div>
        ) : (isError || isMetricsRetrying) && !data ? (
          <ErrorCard
            title="Could not load overview data"
            message="The request for this chip and time range failed. Try again."
            onRetry={() => void refetch()}
            retrying={isFetching}
          />
        ) : (
          <>
            {isError && (
              <RefreshErrorAlert
                message="Could not refresh overview data. The values below may be out of date."
                onRetry={() => void refetch()}
                retrying={isFetching}
              />
            )}
            <OverviewForumTopicsCard
              isExpanded={showForumTopics}
              onToggleExpanded={() => setShowForumTopics((visible) => !visible)}
              isReverseCouplingDirection={isReverseCouplingDirection}
              onToggleCouplingDirection={toggleCouplingDirection}
              topologyId={topologyId}
              colors={colors}
              annotations={annotations}
              onTargetClick={setForumTargetId}
            />

            {/* Summary table — collapsed by default */}
            <Card variant="default" padding="md">
              <details className="group">
                <summary className="flex cursor-pointer list-none items-center gap-3">
                  <div className="min-w-0 flex-1">
                    <h3 className="text-sm font-medium">All Metrics Summary</h3>
                    <p className="text-sm text-base-content/60">
                      Coverage, median, min and max for every metric in the active time range.
                    </p>
                  </div>
                  <div className="hidden flex-wrap justify-end gap-2 sm:flex">
                    <span className="badge badge-success badge-sm">
                      {metricsWithData} with data
                    </span>
                    {emptyMetricCount > 0 && (
                      <span className="badge badge-ghost badge-sm">{emptyMetricCount} empty</span>
                    )}
                  </div>
                  <span className="text-xs font-medium text-primary group-open:hidden">Show</span>
                  <span className="hidden text-xs font-medium text-primary group-open:inline">
                    Hide
                  </span>
                  <ChevronDown
                    className="h-4 w-4 shrink-0 transition-transform group-open:rotate-180"
                    aria-hidden="true"
                  />
                </summary>
                <div className="mt-4">
                  <OverviewSummaryTable rows={summaryRows} />
                </div>
              </details>
            </Card>

            {qubitMetrics.length > 0 && (
              <OverviewMetricsCard
                kind="qubit"
                metrics={qubitMetrics}
                metricData={qubitMetricData}
                qubitCount={qubitCount}
                emptyMetricCount={emptyQubitMetricCount}
                showEmptyMetrics={showEmptyQubitMetrics}
                onToggleShowEmptyMetrics={() => setShowEmptyQubitMetrics((visible) => !visible)}
                isReverseCouplingDirection={isReverseCouplingDirection}
                onToggleCouplingDirection={toggleCouplingDirection}
                topologyId={topologyId}
                colors={colors}
                colorRangeOverrides={colorRangeOverrides}
                onColorRangeChange={updateColorRange}
                annotations={annotations}
                onTargetClick={openMetric}
              />
            )}

            {couplingMetrics.length > 0 && (
              <OverviewMetricsCard
                kind="coupling"
                metrics={couplingMetrics}
                metricData={couplingMetricData}
                qubitCount={qubitCount}
                emptyMetricCount={emptyCouplingMetricCount}
                showEmptyMetrics={showEmptyCouplingMetrics}
                onToggleShowEmptyMetrics={() => setShowEmptyCouplingMetrics((visible) => !visible)}
                isReverseCouplingDirection={isReverseCouplingDirection}
                onToggleCouplingDirection={toggleCouplingDirection}
                topologyId={topologyId}
                colors={colors}
                colorRangeOverrides={colorRangeOverrides}
                onColorRangeChange={updateColorRange}
                annotations={annotations}
                onTargetClick={openMetric}
              />
            )}
          </>
        )}
      </div>

      {inspectedMetric && selectedChip && (
        <OverviewMetricModal
          chipId={selectedChip}
          targetId={inspectedMetric.targetId}
          metricKey={inspectedMetric.metric.key}
          metricTitle={inspectedMetric.metric.title}
          metricUnit={inspectedMetric.metric.unit}
          metricScale={inspectedMetric.metric.scale}
          startAt={queryParams.start_at}
          endAt={queryParams.end_at}
          cooldownId={forumCooldownId}
          onClose={() => setInspectedMetric(null)}
        />
      )}

      {forumTargetId && selectedChip && (
        <OverviewTargetForumDialog
          chipId={selectedChip}
          targetId={forumTargetId}
          cooldownId={forumCooldownId}
          onClose={() => setForumTargetId(null)}
        />
      )}
    </PageContainer>
  );
}
