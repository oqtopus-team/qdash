import { useCallback, useState } from "react";

import { ChipCanvasViewport, type ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";

import { MetricHistoryDialog } from "./MetricHistoryDialog";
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

  const draw = useCallback(
    (frame: ChipCanvasFrame) => drawQubitMetricsFrame(frame, model, unit),
    [model, unit],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) => {
      const cell = model.cells[row * model.cols + col];
      return cell ? (cell.fill ?? colors.base300) : null;
    },
    [model],
  );
  const describeQubit = (qid: string) => {
    const qubit = model.byQid.get(qid);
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
        items={model.items}
        selectedId={selected?.qid ?? null}
        onSelectedIdChange={setSelectedQid}
        getMinimapCellFill={getMinimapCellFill}
        renderTooltip={describeQubit}
        describeItem={describeQubit}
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

      {selected && (
        <MetricHistoryDialog
          open={historyOpen}
          onClose={() => setHistoryOpen(false)}
          title={`${selected.qid} - ${title}`}
          description={formatMetricValue(selected.metric, unit)}
        >
          <QubitMetricHistoryModal
            chipId={chipId}
            qid={selected.qid}
            metricName={metricKey}
            metricUnit={unit}
            metricScale={scale}
            startAt={startAt}
            endAt={endAt}
          />
        </MetricHistoryDialog>
      )}
    </>
  );
}
