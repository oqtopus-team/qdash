import { ChevronDown, Minimize2, MoveHorizontal } from "lucide-react";
import { memo, useId, useMemo, useState } from "react";

import { CdfChart, type CdfSeries } from "@/components/charts/CdfChart";
import { calculateCdf, type CdfMetricData } from "@/components/charts/cdf";

// Single metric CDF props
interface SingleMetricCdfProps {
  metricData: CdfMetricData | null;
  title: string;
  unit: string;
}

// Grouped metrics CDF props
interface GroupedMetricsCdfProps {
  metricsData: {
    key: string;
    title: string;
    data: CdfMetricData | null;
  }[];
  groupTitle: string;
  unit: string;
}

type MetricsCdfChartProps = SingleMetricCdfProps | GroupedMetricsCdfProps;

// Type guard to check if props are for grouped metrics
function isGroupedProps(props: MetricsCdfChartProps): props is GroupedMetricsCdfProps {
  return "metricsData" in props;
}

/** Canvas height that leaves room for the legend within the card's 250px minimum. */
const CHART_HEIGHT = 220;

export const MetricsCdfChart = memo(function MetricsCdfChart(props: MetricsCdfChartProps) {
  const isGrouped = isGroupedProps(props);
  // The fields the series read, so they are rebuilt only when one of them changes.
  const metricsData = isGrouped ? props.metricsData : null;
  const metricData = isGrouped ? null : props.metricData;
  const title = isGrouped ? props.groupTitle : props.title;
  const unit = props.unit;

  const series = useMemo<CdfSeries[]>(() => {
    const metrics = metricsData
      ? // Colors follow the group order, so an empty metric does not shift the others.
        metricsData.map((metric, colorIndex) => ({ ...metric, colorIndex }))
      : [{ key: title, title, data: metricData, colorIndex: undefined }];
    return metrics.flatMap((metric) => {
      const cdf = calculateCdf(metric.data);
      return cdf
        ? [{ id: metric.key, label: metric.title, cdf, colorIndex: metric.colorIndex }]
        : [];
    });
  }, [metricsData, metricData, title]);

  const [isCompact, setIsCompact] = useState(true);
  const [isOpen, setIsOpen] = useState(true);
  const contentId = useId();

  if (series.length === 0) {
    return (
      <div className="flex items-center justify-center h-48 bg-base-200 rounded-lg">
        <span className="text-base-content/50">No data available</span>
      </div>
    );
  }

  return (
    <div
      className={`bg-base-100 rounded-lg shadow-sm border border-base-300 transition-colors ${isCompact ? "max-w-xl mx-auto" : ""}`}
    >
      <div className="flex items-center px-2 py-1 min-h-10">
        <button
          type="button"
          className="btn btn-sm btn-ghost min-h-0 h-8 flex-1 justify-start px-2 font-medium"
          aria-expanded={isOpen}
          aria-controls={contentId}
          onClick={() => setIsOpen((open) => !open)}
        >
          <ChevronDown
            size={16}
            className={`shrink-0 transition-transform ${isOpen ? "rotate-180" : ""}`}
            aria-hidden="true"
          />
          <span>CDF - {title}</span>
        </button>
        <button
          type="button"
          className="btn btn-xs btn-ghost ml-auto"
          onClick={() => setIsCompact((compact) => !compact)}
          title={isCompact ? "Expand width" : "Compact width"}
        >
          {isCompact ? (
            <MoveHorizontal data-icon="inline-start" aria-hidden="true" />
          ) : (
            <Minimize2 data-icon="inline-start" aria-hidden="true" />
          )}
          <span className="text-xs">{isCompact ? "Expand" : "Compact"}</span>
        </button>
      </div>
      {isOpen && (
        <div
          id={contentId}
          className="p-2 w-full border-t border-base-300"
          style={{ minHeight: 250 }}
        >
          <CdfChart series={series} title={title} unit={unit} height={CHART_HEIGHT} showLegend />
        </div>
      )}
    </div>
  );
});
