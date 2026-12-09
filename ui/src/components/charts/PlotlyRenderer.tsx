"use client";

import { useMemo } from "react";
import { lazyComponent } from "@/lib/lazyComponent";
import { useQuery } from "@tanstack/react-query";
import type { Data, Layout, PlotMouseEvent } from "plotly.js";

// Plotly is large; load it only in the browser when a figure is actually shown.
const Plot = lazyComponent(() => import("@/components/charts/Plot"));

/**
 * How a figure is sized.
 * - `figure`: keep the width and height stored in the figure JSON (default).
 * - `container`: ignore the stored size and fill the parent element, resizing with it.
 *   The parent must have a definite width and height.
 */
export type PlotlySizing = "figure" | "container";

/** Builds the Plotly layout and config for a sizing mode. */
export function plotlySizingProps(
  layout: Partial<Layout> | undefined,
  sizing: PlotlySizing,
): {
  layout: Partial<Layout>;
  config: { displayModeBar: true; responsive: boolean };
  useResizeHandler: boolean;
  style: { width: string; height: string };
} {
  if (sizing === "container") {
    // Drop the stored pixel size so Plotly measures the container instead.
    const fitted: Partial<Layout> = { ...layout, autosize: true };
    delete fitted.width;
    delete fitted.height;
    return {
      layout: fitted,
      config: { displayModeBar: true, responsive: true },
      useResizeHandler: true,
      style: { width: "100%", height: "100%" },
    };
  }
  return {
    // Preserve original width/height from the figure JSON
    layout: { ...layout, autosize: false },
    config: { displayModeBar: true, responsive: false },
    useResizeHandler: false,
    style: { width: "auto", height: "auto" },
  };
}

export function PlotlyRenderer({
  fullPath,
  className = "",
  onClick,
  highlightPoint,
  sizing = "figure",
}: {
  fullPath: string;
  className?: string;
  onClick?: (event: PlotMouseEvent) => void;
  highlightPoint?: { x: number; y: number; label?: string } | null;
  sizing?: PlotlySizing;
}) {
  const { data: figure, error } = useQuery({
    queryKey: ["plotly-figure", fullPath],
    queryFn: async () => {
      const res = await fetch(fullPath);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return res.json();
    },
  });

  const highlightX = highlightPoint?.x;
  const highlightY = highlightPoint?.y;
  const highlightLabel = highlightPoint?.label;
  // Stable props, so a parent re-render does not make Plotly redraw an unchanged figure.
  const sized = useMemo(
    () => (figure ? plotlySizingProps(figure.layout, sizing) : null),
    [figure, sizing],
  );
  const data = useMemo<Data[]>(() => {
    if (!figure) return [];
    if (highlightX === undefined || highlightY === undefined) return figure.data;
    return [
      ...figure.data,
      {
        x: [highlightX],
        y: [highlightY],
        type: "scatter" as const,
        mode: "markers+text" as const,
        name: highlightLabel ?? "Manual correction",
        text: [highlightLabel ?? "Selected"],
        textposition: "top center" as const,
        marker: {
          color: "var(--color-error)",
          size: 12,
          symbol: "x",
          line: { width: 2 },
        },
        hovertemplate: "x=%{x}<br>y=%{y}<extra>Manual correction</extra>",
      },
    ];
  }, [figure, highlightX, highlightY, highlightLabel]);

  if (error) return <div className="text-error">Failed to load plot</div>;
  if (!figure || !sized) return <div>Loading...</div>;

  return (
    <div className={className}>
      <Plot
        data={data}
        layout={sized.layout}
        config={sized.config}
        useResizeHandler={sized.useResizeHandler}
        onClick={onClick}
        style={sized.style}
      />
    </div>
  );
}
