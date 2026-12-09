"use client";

import { lazyComponent } from "@/lib/lazyComponent";
import { executionFigureUrl } from "@/lib/utils/executionFiles";

const PlotlyRenderer = lazyComponent(async () => ({
  default: (await import("@/components/charts/PlotlyRenderer")).PlotlyRenderer,
}));

interface InteractiveFigureContentProps {
  figureJsonPath: string;
  figureIndex?: number;
  totalFigures?: number;
  onNavigatePrevious?: () => void;
  onNavigateNext?: () => void;
}

export function InteractiveFigureContent({
  figureJsonPath,
  figureIndex,
  totalFigures,
  onNavigatePrevious,
  onNavigateNext,
}: InteractiveFigureContentProps) {
  const showNavigation =
    totalFigures !== undefined &&
    totalFigures > 1 &&
    figureIndex !== undefined &&
    onNavigatePrevious &&
    onNavigateNext;

  return (
    <>
      <div className="w-fit max-w-full h-fit max-h-[78vh] bg-white rounded-[var(--radius-box)] p-4 shadow overflow-auto">
        <PlotlyRenderer fullPath={executionFigureUrl(figureJsonPath)} />
      </div>
      {showNavigation && (
        <div className="mt-4 flex justify-center gap-2">
          <button className="btn btn-xs" onClick={onNavigatePrevious} disabled={figureIndex === 0}>
            ◀
          </button>
          <span className="text-sm">
            {figureIndex! + 1} / {totalFigures}
          </span>
          <button
            className="btn btn-xs"
            onClick={onNavigateNext}
            disabled={figureIndex === totalFigures! - 1}
          >
            ▶
          </button>
        </div>
      )}
    </>
  );
}
