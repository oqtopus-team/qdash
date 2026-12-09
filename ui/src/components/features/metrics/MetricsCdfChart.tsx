"use client";

import { lazyComponent } from "@/lib/lazyComponent";
import { ChevronDown, Minimize2, MoveHorizontal } from "lucide-react";
import { memo, useId, useMemo, useState } from "react";
import { useIsDarkTheme } from "@/contexts/ThemeContext";
import { chartTheme } from "@/lib/chartTheme";

const Plot = lazyComponent(() => import("@/components/charts/Plot"));

interface MetricDataItem {
  value: number | null;
}

// Single metric CDF props
interface SingleMetricCdfProps {
  metricData: { [key: string]: MetricDataItem } | null;
  title: string;
  unit: string;
}

// Grouped metrics CDF props
interface GroupedMetricsCdfProps {
  metricsData: {
    key: string;
    title: string;
    data: { [key: string]: MetricDataItem } | null;
  }[];
  groupTitle: string;
  unit: string;
}

type MetricsCdfChartProps = SingleMetricCdfProps | GroupedMetricsCdfProps;

// Type guard to check if props are for grouped metrics
function isGroupedProps(props: MetricsCdfChartProps): props is GroupedMetricsCdfProps {
  return "metricsData" in props;
}

// Color palette for multiple metrics
interface CdfDataPoint {
  cdfX: number[];
  cdfY: number[];
  median: number;
}

function calculateCdf(data: { [key: string]: MetricDataItem } | null): CdfDataPoint | null {
  if (!data) return null;

  const values = Object.values(data)
    .map((item) => item.value)
    .filter((v): v is number => v !== null && !isNaN(v))
    .sort((a, b) => a - b);

  if (values.length === 0) return null;

  const n = values.length;
  const cdfX: number[] = [];
  const cdfY: number[] = [];

  const minValue = values[0];
  const maxValue = values[n - 1];
  const range = maxValue - minValue;
  const extension = range * 0.05; // Extend by 5% of range

  // Add starting point at 0% (extend slightly before min value)
  cdfX.push(minValue - extension);
  cdfY.push(0);

  values.forEach((value, index) => {
    cdfX.push(value);
    cdfY.push(((index + 1) / n) * 100);
  });

  // Add flat tail at 100% (extend slightly beyond max value)
  cdfX.push(maxValue + extension);
  cdfY.push(100);

  const median = values[Math.floor(n / 2)];

  return { cdfX, cdfY, median };
}

const PLOT_CONFIG = { displayModeBar: false, responsive: true };
const PLOT_STYLE = { width: "100%", height: "100%" };

export const MetricsCdfChart = memo(function MetricsCdfChart(props: MetricsCdfChartProps) {
  const isDark = useIsDarkTheme();
  const palette = chartTheme(isDark);
  const isGrouped = isGroupedProps(props);
  // The fields the traces read, so they are rebuilt only when one of them changes.
  const metricsData = isGrouped ? props.metricsData : null;
  const metricData = isGrouped ? null : props.metricData;
  const title = isGrouped ? props.groupTitle : props.title;
  const unit = props.unit;

  const plotData = useMemo(() => {
    const traces: Record<string, unknown>[] = [];

    if (metricsData) {
      // Grouped metrics mode
      metricsData.forEach((metric, index) => {
        const cdf = calculateCdf(metric.data);
        if (!cdf) return;

        const color = palette.series[index % palette.series.length];
        const n = cdf.cdfX.length - 2; // Subtract the extension points

        // CDF line
        traces.push({
          x: cdf.cdfX,
          y: cdf.cdfY,
          type: "scatter",
          mode: "lines",
          name: `${metric.title} (n=${n})`,
          line: { color, width: 2, shape: "hv" },
          hovertemplate: `${metric.title}: %{x:.3f}<br>Percentile: %{y:.1f}%<extra></extra>`,
        });

        // Median reference line (vertical) - shown in legend
        traces.push({
          x: [cdf.median, cdf.median],
          y: [0, 50],
          type: "scatter",
          mode: "lines",
          name: `${metric.title} Median: ${cdf.median.toFixed(2)}`,
          line: { color, width: 1, dash: "dot" },
          hoverinfo: "skip",
        });
      });

      return traces.length > 0 ? traces : null;
    } else {
      // Single metric mode
      const cdf = calculateCdf(metricData);
      if (!cdf) return null;

      const n = cdf.cdfX.length - 2;

      traces.push(
        {
          x: cdf.cdfX,
          y: cdf.cdfY,
          type: "scatter",
          mode: "lines",
          name: `${title} (n=${n})`,
          line: { color: palette.accent, width: 2, shape: "hv" },
          hovertemplate: `${title}: %{x:.3f} ${unit}<br>Percentile: %{y:.1f}%<extra></extra>`,
        },
        {
          x: [cdf.median, cdf.median],
          y: [0, 50],
          type: "scatter",
          mode: "lines",
          name: `Median: ${cdf.median.toFixed(2)}`,
          line: { color: palette.accent, width: 1, dash: "dot" },
          hoverinfo: "skip",
        },
      );

      return traces;
    }
  }, [palette, metricsData, metricData, title, unit]);

  const layout = useMemo(
    () => ({
      autosize: true,
      height: 250,
      margin: { l: 50, r: 20, t: 10, b: 50 },
      xaxis: {
        title: { text: `${title} (${unit})`, font: { size: 11 } },
        zeroline: false,
        automargin: true,
      },
      yaxis: {
        title: { text: "Cumulative %", font: { size: 11 } },
        range: [0, 100],
        zeroline: false,
        automargin: true,
      },
      showlegend: true,
      legend: {
        orientation: "h" as const,
        y: -0.3,
        x: 0.5,
        xanchor: "center" as const,
        font: { size: 10 },
        yref: "container" as const,
      },
      hovermode: "x unified" as const,
    }),
    [title, unit],
  );

  const [isCompact, setIsCompact] = useState(true);
  const [isOpen, setIsOpen] = useState(true);
  const contentId = useId();

  if (!plotData) {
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
          <Plot
            data={plotData}
            layout={layout}
            config={PLOT_CONFIG}
            useResizeHandler={true}
            style={PLOT_STYLE}
          />
        </div>
      )}
    </div>
  );
});
