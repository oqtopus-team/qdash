import { memo, useCallback, useMemo } from "react";

import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";

import type { CouplingMetricGridProps } from "./CouplingMetricGrid";
import { drawOverviewCouplingFrame } from "./overviewCanvasDraw";
import { useOverviewCouplingModel } from "./overviewCanvasModel";
import type { OverviewExplorerSource } from "./OverviewCanvasExplorerDialog";
import { OverviewChipCanvas } from "./OverviewChipCanvas";

interface OverviewCouplingCanvasProps extends CouplingMetricGridProps {
  /** Names the heatmap and its explorer, e.g. the metric title. */
  title?: string;
}

/**
 * Canvas (Beta) counterpart of `CouplingMetricGrid`: the same props, with each coupling drawn
 * between its qubits on one high-DPI canvas, and a zoomable explorer for close inspection.
 */
export const OverviewCouplingCanvas = memo(function OverviewCouplingCanvas({
  title,
  maxCellSize = 60,
  onCouplingClick,
  ...gridProps
}: OverviewCouplingCanvasProps) {
  const model = useOverviewCouplingModel(gridProps);
  const summary = gridProps.presentation === "summary";
  const name = title ?? (summary ? "Coupling summaries" : "Coupling metric");

  const draw = useCallback(
    (frame: ChipCanvasFrame) => drawOverviewCouplingFrame(frame, model),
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
      searchLabel: "Jump to coupling, qubit, or MUX",
      searchPlaceholder: "0-1, Q12, or MUX 3",
      getMinimapCellFill: (row: number, col: number, colors: CanvasThemeColors) =>
        model.qidAt[row * model.cols + col] === undefined ? null : colors.base200,
      getMinimapItemFill: (id: string, colors: CanvasThemeColors) => {
        const badge = model.couplingById.get(id);
        if (!badge) return null;
        if (summary) {
          return badge.hasTargetNote
            ? colors.warning
            : badge.hasForumDiscussion
              ? colors.info
              : null;
        }
        return badge.fill ?? colors.base300;
      },
    }),
    [model, draw, summary],
  );

  return (
    <OverviewChipCanvas
      ariaLabel={`${name} coupling heatmap`}
      title={name}
      maxCellSize={maxCellSize}
      source={source}
      onActivate={onCouplingClick}
      activateLabel={summary ? "Edit pinned summary" : "Inspect metric & notes"}
    />
  );
});
