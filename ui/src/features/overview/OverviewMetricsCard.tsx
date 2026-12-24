import { useEffect, useMemo, useRef, type ReactNode } from "react";

import { ArrowRightLeft, ChevronDown } from "lucide-react";

import { Card } from "@/components/ui/Card";
import { ColorRangeSlider } from "@/components/ui/ColorRangeSlider";
import { LinearGauge } from "@/components/ui/LinearGauge";
import { useChipGridRenderer } from "@/hooks/useChipGridRenderer";
import type { MetricConfig } from "@/hooks/useMetricsConfig";
import { resolveMetricColorRange, type StoredColorRanges } from "@/lib/metricColorRanges";
import type { ColorRange } from "@/lib/utils/color-scale";

import { CouplingMetricGrid, type CouplingMetricGridProps } from "./CouplingMetricGrid";
import { OverviewCdfChart } from "./OverviewCdfChart";
import { OverviewCouplingCanvas } from "./OverviewCouplingCanvas";
import { OverviewQubitCanvas } from "./OverviewQubitCanvas";
import { QubitMetricGrid, type QubitMetricGridProps } from "./QubitMetricGrid";
import { coverageOf, type MetricMap } from "./overviewMetricData";
import type { OverviewAnnotations } from "./useOverviewAnnotations";

type MetricKind = "qubit" | "coupling";

const KIND_COPY: Record<
  MetricKind,
  {
    title: string;
    description: string;
    toggleMarginClass: string;
    listSpacingClass: string;
  }
> = {
  qubit: {
    title: "Qubit Metrics",
    description:
      "Click any qubit to update its pinned summary while inspecting the selected metric.",
    toggleMarginClass: "mb-5",
    listSpacingClass: "space-y-8",
  },
  coupling: {
    title: "Coupling Metrics",
    description:
      "Click any coupling to update its pinned summary while inspecting the selected metric.",
    toggleMarginClass: "mb-4",
    listSpacingClass: "space-y-6",
  },
};

function EmptyMetricDisclosure({ children }: { children: ReactNode }) {
  return (
    <details className="group rounded-lg border border-dashed border-base-300 bg-base-200/40">
      <summary className="flex cursor-pointer list-none items-center gap-3 px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">No values in the selected range</p>
          <p className="text-xs text-base-content/50">
            Try a wider time range, or open the topology to inspect individual targets.
          </p>
        </div>
        <span className="text-xs font-medium text-primary group-open:hidden">Show topology</span>
        <span className="hidden text-xs font-medium text-primary group-open:inline">
          Hide topology
        </span>
        <ChevronDown
          className="h-4 w-4 shrink-0 transition-transform group-open:rotate-180"
          aria-hidden="true"
        />
      </summary>
      <div className="border-t border-base-300 p-4">{children}</div>
    </details>
  );
}

/** Toggles between the forward and reverse direction of every coupling grid. */
export function CouplingDirectionToggle({
  isReverse,
  onToggle,
}: {
  isReverse: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className={`btn btn-sm gap-1.5 ${isReverse ? "btn-secondary" : "btn-outline"}`}
      title={isReverse ? "Showing reverse direction" : "Showing forward direction"}
    >
      <ArrowRightLeft data-icon="inline-start" />
      <span className="text-xs">{isReverse ? "Reverse" : "Forward"}</span>
    </button>
  );
}

interface OverviewMetricsCardProps {
  kind: MetricKind;
  metrics: MetricConfig[];
  metricData: Record<string, MetricMap | null>;
  /** Expected qubit count; coupling coverage uses the number of reported couplings instead. */
  qubitCount: number;
  emptyMetricCount: number;
  showEmptyMetrics: boolean;
  onToggleShowEmptyMetrics: () => void;
  isReverseCouplingDirection: boolean;
  onToggleCouplingDirection: () => void;
  topologyId: string;
  colors: string[];
  colorRangeOverrides: StoredColorRanges;
  onColorRangeChange: (metricKey: string, range: ColorRange | null) => void;
  annotations: OverviewAnnotations;
  onTargetClick: (targetId: string, metric: MetricConfig) => void;
}

/** Card listing one topology heatmap and CDF per qubit or coupling metric. */
export function OverviewMetricsCard({
  kind,
  metrics,
  metricData,
  qubitCount,
  emptyMetricCount,
  showEmptyMetrics,
  onToggleShowEmptyMetrics,
  isReverseCouplingDirection,
  onToggleCouplingDirection,
  topologyId,
  colors,
  colorRangeOverrides,
  onColorRangeChange,
  annotations,
  onTargetClick,
}: OverviewMetricsCardProps) {
  const copy = KIND_COPY[kind];
  const [renderer] = useChipGridRenderer();
  const isCanvas = renderer === "canvas";
  const {
    forumLabels,
    forumLinkedQids,
    forumLinkedCouplings,
    forumLinksByTarget,
    notesByMetric,
    notesByTarget,
    targetNotesByTarget,
    targetNotedQids,
    targetNotedCouplings,
  } = annotations;

  // Read by each metric's click handler, which keeps one identity so the memoized grids
  // re-render only when their own data changes.
  const onTargetClickRef = useRef(onTargetClick);
  useEffect(() => {
    onTargetClickRef.current = onTargetClick;
  });

  const rows = useMemo(
    () =>
      metrics.map((m) => {
        const noted = new Set(Object.keys(notesByMetric[m.key] ?? {}));
        const crossMetricNoted = new Set<string>();
        Object.keys(notesByTarget).forEach((targetId) => {
          // Coupling IDs contain "-"; keep only targets of this card's kind.
          if (targetId.includes("-") !== (kind === "coupling")) return;
          if (!noted.has(targetId)) crossMetricNoted.add(targetId);
        });
        const total =
          kind === "qubit"
            ? qubitCount
            : metricData[m.key]
              ? Object.keys(metricData[m.key] ?? {}).length
              : 0;
        return {
          m,
          noted,
          crossMetricNoted,
          cov: coverageOf(metricData[m.key], total),
          colorRange: resolveMetricColorRange(
            Object.values(metricData[m.key] ?? {}).map((v) => v.value),
            m.colorRange,
            m.scale,
            colorRangeOverrides[m.key],
          ),
          onClick: (targetId: string) => onTargetClickRef.current(targetId, m),
        };
      }),
    [metrics, kind, notesByMetric, notesByTarget, metricData, qubitCount, colorRangeOverrides],
  );

  const renderGrid = (
    m: MetricConfig,
    noted: Set<string>,
    crossMetricNoted: Set<string>,
    onClick: (targetId: string) => void,
    colorRange?: ColorRange | null,
  ) => {
    if (kind === "qubit") {
      const props: QubitMetricGridProps = {
        colorRange,
        metricData: metricData[m.key],
        unit: m.unit,
        topologyId,
        colors,
        notedQids: noted,
        targetNotedQids,
        forumLinkedQids,
        forumLabels,
        forumLinksByTarget,
        crossMetricNotedQids: crossMetricNoted,
        notesByTarget,
        targetNotesByTarget,
        metricKey: m.key,
        onQubitClick: onClick,
      };
      return isCanvas ? (
        <OverviewQubitCanvas {...props} title={m.title} />
      ) : (
        <QubitMetricGrid {...props} />
      );
    }
    const props: CouplingMetricGridProps = {
      colorRange,
      metricData: metricData[m.key],
      unit: m.unit,
      topologyId,
      colors,
      reverseDirection: isReverseCouplingDirection,
      notedTargets: noted,
      targetNotedTargets: targetNotedCouplings,
      forumLinkedTargets: forumLinkedCouplings,
      forumLabels,
      forumLinksByTarget,
      crossMetricNotedTargets: crossMetricNoted,
      notesByTarget,
      targetNotesByTarget,
      metricKey: m.key,
      onCouplingClick: onClick,
    };
    return isCanvas ? (
      <OverviewCouplingCanvas {...props} title={m.title} />
    ) : (
      <CouplingMetricGrid {...props} />
    );
  };

  return (
    <Card variant="default" padding="md" title={copy.title} description={copy.description}>
      {emptyMetricCount > 0 && (
        <button
          type="button"
          className={`${copy.toggleMarginClass} flex w-full items-center justify-between gap-3 rounded-lg border border-dashed border-base-300 bg-base-200/40 px-4 py-3 text-left transition-colors hover:bg-base-200/70`}
          aria-expanded={showEmptyMetrics}
          onClick={onToggleShowEmptyMetrics}
        >
          <span>
            <span className="block text-sm font-medium">
              {emptyMetricCount} {kind} {emptyMetricCount === 1 ? "metric" : "metrics"} without data
            </span>
            <span className="block text-xs text-base-content/50">
              Hidden to keep this overview focused on available results.
            </span>
          </span>
          <span className="flex shrink-0 items-center gap-1.5 text-xs font-medium text-primary">
            {showEmptyMetrics ? "Hide" : "Show"}
            <ChevronDown
              className={`h-4 w-4 transition-transform ${showEmptyMetrics ? "rotate-180" : ""}`}
              aria-hidden="true"
            />
          </span>
        </button>
      )}
      {kind === "coupling" && (
        <div className="mb-4 flex justify-end">
          <CouplingDirectionToggle
            isReverse={isReverseCouplingDirection}
            onToggle={onToggleCouplingDirection}
          />
        </div>
      )}
      <div className={copy.listSpacingClass}>
        {rows.map(({ m, noted, crossMetricNoted, cov, colorRange, onClick }) => {
          if (cov.current === 0 && !showEmptyMetrics) return null;
          return (
            <div
              key={m.key}
              id={`overview-${kind}-metric-${m.key}`}
              className="scroll-mt-32 space-y-2"
            >
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-sm font-medium">{m.title}</h4>
                <span className="badge badge-outline badge-sm">{m.unit}</span>
                {noted.size > 0 && (
                  <span className="badge badge-warning badge-sm">
                    {noted.size} note{noted.size > 1 ? "s" : ""}
                  </span>
                )}
                <div className="ml-auto">
                  <LinearGauge
                    value={cov.pct}
                    current={cov.current}
                    total={cov.total}
                    label="Coverage"
                  />
                </div>
              </div>
              {cov.current === 0 ? (
                <EmptyMetricDisclosure>
                  {renderGrid(m, noted, crossMetricNoted, onClick)}
                </EmptyMetricDisclosure>
              ) : (
                <div className="space-y-3">
                  {colorRange && (
                    <ColorRangeSlider
                      bounds={colorRange.bounds}
                      value={colorRange.effective}
                      isOverridden={colorRange.isOverridden}
                      unit={m.unit}
                      colors={colors}
                      onChange={(range) => onColorRangeChange(m.key, range)}
                      onReset={() => onColorRangeChange(m.key, null)}
                    />
                  )}
                  <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-3">
                    <div className="min-w-0 xl:col-span-2">
                      {renderGrid(
                        m,
                        noted,
                        crossMetricNoted,
                        onClick,
                        colorRange?.effective ?? null,
                      )}
                    </div>
                    <div className="min-w-0 xl:col-span-1">
                      <OverviewCdfChart
                        metricData={metricData[m.key]}
                        title={m.title}
                        unit={m.unit}
                        height={260}
                      />
                    </div>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </Card>
  );
}
