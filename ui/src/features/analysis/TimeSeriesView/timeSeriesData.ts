import type { TimeSeries, TimeSeriesAxis } from "@/components/charts/timeSeries";
import type { MetricConfig } from "@/hooks/useMetricsConfig";
import { formatDateTime } from "@/lib/utils/datetime";

import type { RawTimeSeriesPoint } from "./displayPoint";
import { plotPoints, tableFields, toDisplayPoint } from "./displayPoint";

interface TimeSeriesApiPoint extends RawTimeSeriesPoint {
  calibrated_at: string;
  description?: string;
}

export interface TimeSeriesTableRow {
  qid: string;
  time: string;
  parameter: string;
  value: number;
  error?: number;
  unit: string;
}

interface AxisMetadata {
  unit: string;
  description: string;
}

type AxisMetricConfig = MetricConfig | null | undefined;

const EMPTY_METADATA: AxisMetadata = { unit: "a.u.", description: "" };

/** Orders rows by numeric QID, then by formatted time. */
export function compareTableRows(a: TimeSeriesTableRow, b: TimeSeriesTableRow): number {
  const qidCompare = parseInt(a.qid) - parseInt(b.qid);
  if (qidCompare !== 0) return qidCompare;
  return a.time.localeCompare(b.time);
}

/** Builds the table rows, one chart series per QID, and the axis metadata for one parameter. */
export function buildAxisSeries(
  data: Record<string, unknown> | undefined,
  parameter: string,
  metricConfig: AxisMetricConfig,
  qidColors: Record<string, string>,
  axis: TimeSeriesAxis,
) {
  if (!data) {
    return { tableData: [], series: [], metadata: EMPTY_METADATA };
  }

  const tableRows: TimeSeriesTableRow[] = [];
  Object.entries(data).forEach(([qid, dataPoints]) => {
    if (Array.isArray(dataPoints)) {
      (dataPoints as TimeSeriesApiPoint[]).forEach((point) => {
        tableRows.push({
          qid,
          time: formatDateTime(point.calibrated_at),
          parameter,
          ...tableFields(toDisplayPoint(point, metricConfig)),
        });
      });
    }
  });
  const sortedTableData = tableRows.sort(compareTableRows);

  const title = metricConfig?.title || parameter;
  const series = Object.entries(data)
    .filter((entry): entry is [string, TimeSeriesApiPoint[]] => Array.isArray(entry[1]))
    .sort(([a], [b]) => parseInt(a) - parseInt(b))
    .map(([qid, dataPoints]): TimeSeries => ({
      id: `${axis}:${qid}`,
      label: `${title} Q${qid}`,
      color: qidColors[qid],
      axis,
      unit: metricConfig?.unit ?? dataPoints[0]?.unit,
      points: plotPoints(dataPoints, metricConfig),
    }))
    .filter(({ points }) => points.length > 0);

  const firstEntry = Object.entries(data)[0];
  let metadata = EMPTY_METADATA;
  if (firstEntry && Array.isArray(firstEntry[1]) && firstEntry[1].length > 0) {
    const firstPoint = firstEntry[1][0] as TimeSeriesApiPoint;
    metadata = {
      unit: firstPoint.unit || "a.u.",
      description: firstPoint.description || "",
    };
  }

  return { tableData: sortedTableData, series, metadata };
}

/** Name of a parameter with the unit its values are shown in, such as `T1 [μs]`. */
export function axisLabel(
  parameter: string,
  metadata: AxisMetadata,
  metricConfig: AxisMetricConfig,
): string {
  const name = metricConfig?.title || metadata.description || parameter;
  return `${name} [${metricConfig?.unit || metadata.unit}]`;
}

/** Data table columns; a parameter column is added when two parameters are plotted. */
export function buildTableColumns(showSecondaryAxis: boolean) {
  const baseColumns = [
    { key: "qid", label: "QID", sortable: true, className: "text-left" },
    { key: "time", label: "Time", sortable: true, className: "text-left" },
  ];

  if (showSecondaryAxis) {
    baseColumns.push({
      key: "parameter",
      label: "Parameter",
      sortable: true,
      className: "text-left",
    });
  }

  return [
    ...baseColumns,
    {
      key: "value",
      label: "Value",
      sortable: false,
      className: "text-center",
      render: (value: unknown) => (typeof value === "number" ? value.toFixed(4) : String(value)),
    },
    {
      key: "error",
      label: "Error",
      sortable: false,
      className: "text-center",
      render: (value: unknown) =>
        value !== undefined && value !== null && typeof value === "number"
          ? `\u00B1${value.toFixed(4)}`
          : "-",
    },
    { key: "unit", label: "Unit", sortable: false, className: "text-center" },
  ];
}
