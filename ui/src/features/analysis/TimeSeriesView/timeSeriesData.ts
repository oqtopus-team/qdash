import type { MetricConfig } from "@/hooks/useMetricsConfig";
import type { ChartTheme } from "@/lib/chartTheme";
import { formatDateTime } from "@/lib/utils/datetime";
import type { Layout } from "plotly.js";

import type { RawTimeSeriesPoint } from "./displayPoint";
import { plotSeries, tableFields, toDisplayPoint } from "./displayPoint";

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

/**
 * Builds the table rows, Plotly traces and axis metadata for one parameter. The primary axis uses
 * solid lines with circles; the secondary axis uses dashed lines with diamonds on `y2`.
 */
export function buildAxisSeries(
  data: Record<string, unknown> | undefined,
  parameter: string,
  metricConfig: AxisMetricConfig,
  qidColors: Record<string, string>,
  axis: "primary" | "secondary",
) {
  if (!data) {
    return { tableData: [], traces: [], metadata: EMPTY_METADATA };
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

  const qidData: Record<string, { x: string[]; y: number[]; error: number[] }> = {};
  Object.entries(data).forEach(([qid, dataPoints]) => {
    if (Array.isArray(dataPoints)) {
      const series = plotSeries(dataPoints as TimeSeriesApiPoint[], metricConfig);
      if (series) qidData[qid] = series;
    }
  });

  const isSecondary = axis === "secondary";
  const title = metricConfig?.title || parameter;
  const sortedQids = Object.keys(qidData).sort((a, b) => parseInt(a) - parseInt(b));
  const traces = sortedQids.map((qid) => ({
    x: qidData[qid].x,
    y: qidData[qid].y,
    error_y: {
      type: "data" as const,
      array: qidData[qid].error as Plotly.Datum[],
      visible: true,
      color: qidColors[qid],
    },
    type: "scatter" as const,
    mode: "lines+markers" as const,
    name: `${title} Q${qid}`,
    yaxis: isSecondary ? "y2" : "y",
    line: {
      shape: "linear" as const,
      width: 2,
      ...(isSecondary && { dash: "dash" as const }),
      color: qidColors[qid],
    },
    marker: {
      size: 8,
      symbol: isSecondary ? "diamond" : "circle",
      color: qidColors[qid],
    },
    hovertemplate:
      `<b>${title}</b><br>` +
      "Time: %{x}<br>Value: %{y:.6g}" +
      (qidData[qid].error[0] ? "<br>Error: ±%{error_y.array:.6g}" : "") +
      "<br>QID: " +
      qid +
      "<extra></extra>",
  }));

  const firstEntry = Object.entries(data)[0];
  let metadata = EMPTY_METADATA;
  if (firstEntry && Array.isArray(firstEntry[1]) && firstEntry[1].length > 0) {
    const firstPoint = firstEntry[1][0] as TimeSeriesApiPoint;
    metadata = {
      unit: firstPoint.unit || "a.u.",
      description: firstPoint.description || "",
    };
  }

  return { tableData: sortedTableData, traces, metadata };
}

interface TimeSeriesLayoutArgs {
  palette: ChartTheme;
  selectedParameter: string;
  secondaryParameter: string | null;
  metadata: AxisMetadata;
  secondaryMetadata: AxisMetadata;
  currentMetricConfig: AxisMetricConfig;
  secondaryMetricConfig: AxisMetricConfig;
  showSecondaryAxis: boolean;
}

/** Plot layout with an optional right-hand y-axis for the secondary parameter. */
export function buildTimeSeriesLayout({
  palette,
  selectedParameter,
  secondaryParameter,
  metadata,
  secondaryMetadata,
  currentMetricConfig,
  secondaryMetricConfig,
  showSecondaryAxis,
}: TimeSeriesLayoutArgs): Partial<Layout> {
  const baseLayout: Partial<Layout> = {
    title: {
      text: showSecondaryAxis
        ? `${currentMetricConfig?.title || selectedParameter} & ${secondaryMetricConfig?.title || secondaryParameter}`
        : `${currentMetricConfig?.title || selectedParameter} Time Series by QID`,
      font: { size: 24 },
    },
    xaxis: {
      title: { text: "Time (JST)" },
      type: "date",
      tickformat: "%Y-%m-%d %H:%M",
      zeroline: false,
      automargin: true,
      domain: showSecondaryAxis ? [0, 0.92] : [0, 1],
    },
    yaxis: {
      type: "linear",
      zeroline: false,
      automargin: true,
      exponentformat: "e" as const,
      title: {
        text: `${currentMetricConfig?.title || metadata.description} [${currentMetricConfig?.unit || metadata.unit}]`,
        font: { color: palette.accent },
      },
      tickfont: { color: palette.accent },
    },
    showlegend: true,
    legend: {
      x: 1.02,
      y: 1,
      xanchor: "left",
      yanchor: "top",
    },
    autosize: true,
    margin: { l: 80, r: showSecondaryAxis ? 180 : 150, t: 100, b: 80 },
    hovermode: "closest",
  };

  // Add secondary y-axis if enabled
  if (showSecondaryAxis) {
    baseLayout.yaxis2 = {
      type: "linear",
      overlaying: "y",
      side: "right",
      zeroline: false,
      automargin: true,
      exponentformat: "e" as const,
      title: {
        text: `${secondaryMetricConfig?.title || secondaryMetadata.description} [${secondaryMetricConfig?.unit || secondaryMetadata.unit}]`,
        font: { color: palette.secondary },
      },
      tickfont: { color: palette.secondary },
    };
  }

  return baseLayout;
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
