import { lazyComponent } from "@/lib/lazyComponent";
import type { ReactNode } from "react";
import { useMemo, useState, useEffect } from "react";

import type { PlotData, Layout, Config, Font } from "plotly.js";

import { ChartCard } from "@/components/charts/ChartCard";

const Plot = lazyComponent(
  () => import("@/components/charts/Plot"),
  <div className="flex items-center justify-center h-full">
    <div className="loading loading-spinner loading-lg text-primary"></div>
  </div>,
);

interface PlotCardProps {
  title: string;
  icon?: ReactNode;
  isLoading?: boolean;
  hasData?: boolean;
  emptyStateMessage?: string;
  plotData: Partial<PlotData>[];
  layout: Partial<Layout>;
  config?: Partial<Config>;
  height?: string;
  mobileHeight?: string;
  className?: string;
  children?: ReactNode; // For additional content like controls
}

/**
 * Plotly chart in a `ChartCard`
 */
export function PlotCard({
  title,
  icon,
  isLoading,
  hasData,
  emptyStateMessage,
  plotData,
  layout,
  config,
  height,
  mobileHeight,
  className,
  children,
}: PlotCardProps) {
  // Track if mobile for layout adjustments
  const [isMobile, setIsMobile] = useState(false);

  useEffect(() => {
    const checkMobile = () => setIsMobile(window.innerWidth < 640);
    checkMobile();
    window.addEventListener("resize", checkMobile);
    return () => window.removeEventListener("resize", checkMobile);
  }, []);

  // Adjust layout for mobile: hide the legend, use compact margins, and let
  // axes grow the margins so tick labels and titles (including a right-hand
  // secondary axis) are not clipped by the compact defaults.
  const responsiveLayout = useMemo<Partial<Layout>>(() => {
    if (!isMobile) return layout;

    return {
      ...layout,
      showlegend: false,
      margin: { l: 50, r: 20, t: 80, b: 80 },
      xaxis: {
        ...(layout.xaxis ?? {}),
        automargin: true,
      },
      yaxis: {
        ...(layout.yaxis ?? {}),
        automargin: true,
      },
      ...(layout.yaxis2 ? { yaxis2: { ...layout.yaxis2, automargin: true } } : {}),
      title: layout.title
        ? typeof layout.title === "string"
          ? { text: layout.title, font: { size: 14 } }
          : {
              ...layout.title,
              font: {
                ...(layout.title as { font?: Partial<Font> }).font,
                size: 14,
              },
            }
        : undefined,
    };
  }, [layout, isMobile]);

  const defaultConfig = useMemo(
    () => ({
      displaylogo: false,
      responsive: true,
      toImageButtonOptions: {
        format: "svg" as const,
        filename: "plot_export",
        height: 600,
        width: 800,
        scale: 2,
      },
    }),
    [],
  );

  const mergedConfig = useMemo(
    () => ({
      ...defaultConfig,
      ...config,
    }),
    [defaultConfig, config],
  );

  return (
    <ChartCard
      title={title}
      icon={icon}
      isLoading={isLoading}
      hasData={hasData}
      emptyStateMessage={emptyStateMessage}
      height={height}
      mobileHeight={mobileHeight}
      className={className}
      controls={children}
    >
      {plotData.length > 0 && (
        <Plot
          data={plotData}
          layout={responsiveLayout}
          config={mergedConfig}
          style={{ width: "100%", height: "100%" }}
          useResizeHandler={true}
        />
      )}
    </ChartCard>
  );
}
