import type { CSSProperties, ReactNode } from "react";

interface ChartCardProps {
  title: string;
  icon?: ReactNode;
  isLoading?: boolean;
  hasData?: boolean;
  emptyStateMessage?: string;
  /** Height of the chart area from the `sm` breakpoint up. */
  height?: string;
  /** Height of the chart area below the `sm` breakpoint. */
  mobileHeight?: string;
  className?: string;
  /** Content beside the title, such as controls or a notice. */
  controls?: ReactNode;
  /** The chart, which fills the chart area. Rendered only when loaded with data. */
  children: ReactNode;
}

/** Card frame of a chart with its loading and empty states, independent of the chart library. */
export function ChartCard({
  title,
  icon,
  isLoading = false,
  hasData = true,
  emptyStateMessage = "No data available",
  height = "550px",
  mobileHeight = "400px",
  className = "",
  controls,
  children,
}: ChartCardProps) {
  const plotAreaStyle = {
    "--plot-card-height": height,
    "--plot-card-mobile-height": mobileHeight,
  } as CSSProperties;

  return (
    <div className={`card bg-base-100 border border-base-300 shadow-sm p-3 sm:p-4 ${className}`}>
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <h2 className="text-sm font-medium flex items-center gap-2 min-w-0">
          {icon}
          {title}
        </h2>
        {controls}
      </div>

      <div
        className="relative w-full h-(--plot-card-mobile-height) sm:h-(--plot-card-height)"
        style={plotAreaStyle}
        data-testid="plot-card-area"
      >
        {isLoading && (
          <div className="flex items-center justify-center h-full absolute inset-0 z-10">
            <div className="loading loading-spinner loading-lg text-primary"></div>
          </div>
        )}

        {!isLoading && !hasData && (
          <div className="flex items-center justify-center h-full text-base-content/70">
            <div className="text-center">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                className="w-8 h-8 mx-auto mb-2 opacity-50"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M3 3v18h18"></path>
                <path d="M3 12h18"></path>
                <path d="M12 3v18"></path>
              </svg>
              <p className="text-sm">{emptyStateMessage}</p>
            </div>
          </div>
        )}

        {!isLoading && hasData && children}
      </div>
    </div>
  );
}
