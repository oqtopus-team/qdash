import { useCallback, useMemo, useState } from "react";

import { ChipCanvasViewport, type ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import type { GridCell } from "@/components/canvas/chipCanvasMath";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

import { drawQubitMetricsFrame } from "./qubitMetricsCanvasDraw";
import { resolveQubitSearch, useQubitCanvasModel } from "./qubitMetricsCanvasModel";
import { QubitMetricHistoryModal } from "./QubitMetricHistoryModal";
import type { QubitMetricsGridProps } from "./QubitMetricsGrid";
import { formatMetricValue, QubitMetricsInspector } from "./QubitMetricsInspector";

/**
 * Canvas renderer of the qubit metrics chip, a drop-in alternative to `QubitMetricsGrid` for
 * large chips (144 to 1024 qubits). It pans and zooms like a design canvas, shows more text as
 * cells grow, and inspects the selected qubit in a side panel instead of a modal.
 */
export function QubitMetricsCanvas({
  metricData,
  title,
  metricKey,
  unit,
  scale,
  colorScale,
  gridSize = 8,
  chipId,
  topologyId,
  startAt,
  endAt,
}: QubitMetricsGridProps) {
  const model = useQubitCanvasModel({ metricData, colorScale, gridSize, topologyId });
  const [selectedQid, setSelectedQid] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);

  // A qubit that leaves the layout (another chip or topology) drops the selection.
  const selected = selectedQid !== null ? (model.byQid.get(selectedQid) ?? null) : null;
  const selectedCell = useMemo<GridCell | null>(
    () => (selected ? { row: selected.row, col: selected.col } : null),
    [selected],
  );

  const cellAt = useCallback(
    (row: number, col: number) => model.cells[row * model.cols + col] ?? null,
    [model],
  );
  const draw = useCallback(
    (frame: ChipCanvasFrame) => drawQubitMetricsFrame(frame, model, unit),
    [model, unit],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) => {
      const cell = cellAt(row, col);
      return cell ? (cell.fill ?? colors.base300) : null;
    },
    [cellAt],
  );
  const isCellPopulated = useCallback(
    (row: number, col: number) => cellAt(row, col) !== null,
    [cellAt],
  );
  const handleSelectedCellChange = useCallback(
    (cell: GridCell | null) =>
      setSelectedQid(cell ? (cellAt(cell.row, cell.col)?.qid ?? null) : null),
    [cellAt],
  );
  const describeCell = (cell: GridCell) => {
    const qubit = cellAt(cell.row, cell.col);
    return qubit ? `Q${qubit.qid}: ${formatMetricValue(qubit.metric, unit)}` : "";
  };

  const muxId = selected ? (model.qidToMux.get(Number(selected.qid)) ?? null) : null;

  return (
    <>
      <ChipCanvasViewport
        rows={model.rows}
        cols={model.cols}
        ariaLabel={`${title} chip canvas`}
        draw={draw}
        getMinimapCellFill={getMinimapCellFill}
        isCellPopulated={isCellPopulated}
        selectedCell={selectedCell}
        onSelectedCellChange={handleSelectedCellChange}
        renderTooltip={describeCell}
        describeCell={describeCell}
        onSearch={(query) => resolveQubitSearch(query, model)}
        searchLabel="Jump to qubit or MUX"
        searchPlaceholder="Q12 or MUX 3"
        aside={
          selected && (
            <QubitMetricsInspector
              chipId={chipId}
              qid={selected.qid}
              title={title}
              metricKey={metricKey}
              unit={unit}
              metric={selected.metric}
              muxId={muxId}
              onOpenHistory={() => setHistoryOpen(true)}
              onClose={() => setSelectedQid(null)}
            />
          )
        }
      />

      <Dialog open={historyOpen && selected !== null} onOpenChange={setHistoryOpen}>
        <DialogContent
          className="max-sm:top-auto max-sm:bottom-0 max-sm:translate-y-0 max-sm:rounded-b-none w-full p-0 h-[90vh] sm:h-[95vh] !overflow-hidden flex flex-col"
          style={{ maxWidth: "1800px" }}
        >
          {selected && (
            <>
              <div className="px-4 sm:px-6 py-3 sm:py-4 border-b border-base-300 flex items-center justify-between">
                <div className="min-w-0 flex-1">
                  <DialogTitle className="text-sm font-medium truncate">
                    {selected.qid} - {title}
                  </DialogTitle>
                  <DialogDescription className="text-sm text-base-content/70 mt-0.5 sm:mt-1">
                    {formatMetricValue(selected.metric, unit)}
                  </DialogDescription>
                </div>
                <button
                  type="button"
                  onClick={() => setHistoryOpen(false)}
                  className="btn btn-ghost btn-sm btn-circle flex-shrink-0 ml-2"
                  aria-label="Close history"
                >
                  ✕
                </button>
              </div>
              <div className="flex-1 overflow-auto p-3 sm:p-6">
                <QubitMetricHistoryModal
                  chipId={chipId}
                  qid={selected.qid}
                  metricName={metricKey}
                  metricUnit={unit}
                  metricScale={scale}
                  startAt={startAt}
                  endAt={endAt}
                />
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
