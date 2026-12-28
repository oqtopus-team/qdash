import { useMemo } from "react";

import type { McpUsageTimeseriesResponse } from "@/schemas";

import { ChartCard } from "@/components/charts/ChartCard";
import { TimeSeriesChart } from "@/components/charts/TimeSeriesChart";
import { useIsDarkTheme } from "@/contexts/ThemeContext";
import { rateSeries, volumeSeries } from "@/features/admin/mcpUsage";
import { chartTheme } from "@/lib/chartTheme";

interface McpUsageChartsProps {
  /** Undefined while it loads. */
  timeseries: McpUsageTimeseriesResponse | undefined;
  /** The tool the time series is limited to, or null for all of them. */
  tool: string | null;
}

const NO_POINTS: McpUsageTimeseriesResponse["points"] = [];

/** Calls and friction, and friction rates and latency, over the window. */
export function McpUsageCharts({ timeseries, tool }: McpUsageChartsProps) {
  const theme = chartTheme(useIsDarkTheme());
  const points = timeseries?.points ?? NO_POINTS;
  const volume = useMemo(() => volumeSeries(points, theme), [points, theme]);
  const rates = useMemo(() => rateSeries(points, theme), [points, theme]);

  const scope = `per UTC ${timeseries?.granularity ?? "day"}, ${tool ?? "all tools"}`;
  const card = {
    isLoading: timeseries === undefined,
    hasData: points.some(({ calls }) => calls > 0),
    emptyStateMessage: tool ? `No calls of ${tool} in this window` : "No calls in this window",
    height: "340px",
    mobileHeight: "320px",
  };

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <ChartCard title="Tool call volume and friction" {...card}>
        <TimeSeriesChart series={volume} title={`Calls ${scope}`} primaryLabel="Calls" showLegend />
      </ChartCard>
      <ChartCard title="Friction rates and latency" {...card}>
        <TimeSeriesChart
          series={rates}
          title={`Rates and mean duration ${scope}`}
          primaryLabel="Rate (%)"
          secondaryLabel="Mean duration (ms)"
          showLegend
        />
      </ChartCard>
    </div>
  );
}
