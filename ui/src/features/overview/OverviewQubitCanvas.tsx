import { memo, useCallback, useMemo } from "react";

import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";

import { drawOverviewQubitFrame } from "./overviewCanvasDraw";
import { useOverviewQubitModel } from "./overviewCanvasModel";
import type { OverviewExplorerSource } from "./OverviewCanvasExplorerDialog";
import { OverviewChipCanvas } from "./OverviewChipCanvas";
import type { QubitMetricGridProps } from "./QubitMetricGrid";

interface OverviewQubitCanvasProps extends QubitMetricGridProps {
  /** Names the heatmap and its explorer, e.g. the metric title. */
  title?: string;
}

/**
 * Canvas (Beta) counterpart of `QubitMetricGrid`: the same props, drawn on one high-DPI canvas
 * so a large chip stays light, with a zoomable explorer for close inspection.
 */
export const OverviewQubitCanvas = memo(function OverviewQubitCanvas({
  title,
  maxCellSize = 60,
  onQubitClick,
  ...gridProps
}: OverviewQubitCanvasProps) {
  const model = useOverviewQubitModel(gridProps);
  const summary = gridProps.presentation === "summary";
  const name = title ?? (summary ? "Qubit summaries" : "Qubit metric");

  const draw = useCallback(
    (frame: ChipCanvasFrame) => drawOverviewQubitFrame(frame, model),
    [model],
  );
  const source = useMemo<OverviewExplorerSource>(
    () => ({
      rows: model.rows,
      cols: model.cols,
      draw,
      items: model.items,
      tooltipFor: model.tooltipFor,
      describe: model.describe,
      search: model.search,
      searchLabel: "Jump to qubit or MUX",
      searchPlaceholder: "Q12 or MUX 3",
      getMinimapCellFill: (row: number, col: number, colors: CanvasThemeColors) => {
        const cell = model.cells[row * model.cols + col];
        if (!cell) return null;
        if (summary) {
          return cell.hasTargetNote
            ? colors.warning
            : cell.hasForumDiscussion
              ? colors.info
              : colors.base300;
        }
        return cell.fill ?? colors.base300;
      },
    }),
    [model, draw, summary],
  );

  return (
    <OverviewChipCanvas
      ariaLabel={`${name} qubit heatmap`}
      title={name}
      maxCellSize={maxCellSize}
      source={source}
      onActivate={onQubitClick}
      activateLabel={summary ? "Edit pinned summary" : "Inspect metric & notes"}
    />
  );
});
