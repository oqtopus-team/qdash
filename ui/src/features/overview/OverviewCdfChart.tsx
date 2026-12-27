import { memo, useMemo } from "react";

import { CdfChart, type CdfSeries } from "@/components/charts/CdfChart";
import { calculateCdf, type CdfMetricData } from "@/components/charts/cdf";

interface OverviewCdfChartProps {
  metricData: CdfMetricData | null;
  title: string;
  unit: string;
  /** Plot height in px. Defaults to 280. */
  height?: number;
}

/**
 * Overview-specific CDF chart for one metric. Strips the daisyUI collapse and
 * max-width wrapper that ships with MetricsCdfChart so it fills the column it
 * sits in next to a heatmap.
 */
export const OverviewCdfChart = memo(function OverviewCdfChart({
  metricData,
  title,
  unit,
  height = 280,
}: OverviewCdfChartProps) {
  const cdf = useMemo(() => calculateCdf(metricData), [metricData]);
  const series = useMemo<CdfSeries[]>(
    () => (cdf ? [{ id: title, label: title, cdf }] : []),
    [cdf, title],
  );

  if (!cdf) {
    return (
      <div
        className="flex items-center justify-center bg-base-200 rounded-lg border border-base-300"
        style={{ height }}
      >
        <span className="text-base-content/50 text-xs">No CDF data</span>
      </div>
    );
  }

  return (
    <div
      className="bg-base-100 rounded-lg shadow-sm border border-base-300 p-2 w-full"
      style={{ minHeight: height }}
    >
      <div className="px-1 pb-1 text-xs font-medium text-base-content/80">
        CDF · {title} <span className="text-base-content/50 font-normal">(n={cdf.n})</span>
      </div>
      <CdfChart series={series} title={title} unit={unit} height={height} />
    </div>
  );
});
