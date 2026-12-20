import { useCallback, useState } from "react";

import { couplingPairKey } from "@/components/canvas/chipCanvasCouplings";
import { ChipCanvasViewport, type ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import { CouplingDirectionToggle } from "@/components/canvas/CouplingDirectionToggle";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";

import { CouplingMetricHistoryModal } from "./CouplingMetricHistoryModal";
import type { CouplingMetricsGridProps } from "./CouplingMetricsGrid";
import { drawCouplingMetricsFrame } from "./couplingMetricsCanvasDraw";
import { resolveCouplingSearch, useCouplingMetricsModel } from "./couplingMetricsCanvasModel";
import { CouplingMetricsInspector } from "./CouplingMetricsInspector";
import { MetricHistoryDialog } from "./MetricHistoryDialog";
import { formatMetricValue } from "./QubitMetricsInspector";

/**
 * Canvas renderer of the coupling metrics chip, a drop-in alternative to `CouplingMetricsGrid`.
 * Couplings are badges at the midpoints of their qubits; the selected one is inspected in a
 * side panel and stays selected when the direction flips.
 */
export function CouplingMetricsCanvas({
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
}: CouplingMetricsGridProps) {
  const [reversed, setReversed] = useState(false);
  const model = useCouplingMetricsModel({ metricData, colorScale, gridSize, topologyId }, reversed);
  // Kept by unordered pair, so the selection survives the direction toggle.
  const [selectedPair, setSelectedPair] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);

  const selectedId = selectedPair !== null ? (model.idByPair.get(selectedPair) ?? null) : null;
  const selected = selectedId !== null ? (model.byId.get(selectedId) ?? null) : null;

  const draw = useCallback(
    (frame: ChipCanvasFrame) => drawCouplingMetricsFrame(frame, model),
    [model],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) =>
      model.qidAt[row * model.cols + col] === undefined ? null : colors.base300,
    [model],
  );
  const getMinimapItemFill = useCallback(
    (id: string, colors: CanvasThemeColors) => model.byId.get(id)?.fill ?? colors.neutral,
    [model],
  );
  const selectCoupling = (id: string | null) => {
    const coupling = id !== null ? model.byId.get(id) : undefined;
    setSelectedPair(coupling ? couplingPairKey(coupling.source, coupling.target) : null);
  };
  const describeCoupling = (id: string) => {
    const coupling = model.byId.get(id);
    return coupling
      ? `${coupling.source}→${coupling.target}: ${formatMetricValue(coupling.metric, unit)}`
      : "";
  };

  return (
    <>
      <ChipCanvasViewport
        rows={model.rows}
        cols={model.cols}
        ariaLabel={`${title} coupling canvas`}
        draw={draw}
        items={model.items}
        selectedId={selectedId}
        onSelectedIdChange={selectCoupling}
        getMinimapCellFill={getMinimapCellFill}
        getMinimapItemFill={getMinimapItemFill}
        renderTooltip={describeCoupling}
        describeItem={describeCoupling}
        onSearch={(query) => resolveCouplingSearch(query, model)}
        searchLabel="Jump to coupling, qubit, or MUX"
        searchPlaceholder="0-1, Q12, or MUX 3"
        toolbarExtra={
          <CouplingDirectionToggle reversed={reversed} onToggle={() => setReversed((r) => !r)} />
        }
        aside={
          selected && (
            <CouplingMetricsInspector
              chipId={chipId}
              couplingId={selected.id}
              title={title}
              metricKey={metricKey}
              unit={unit}
              metric={selected.metric}
              onOpenHistory={() => setHistoryOpen(true)}
              onClose={() => setSelectedPair(null)}
            />
          )
        }
      />

      {selected && (
        <MetricHistoryDialog
          open={historyOpen}
          onClose={() => setHistoryOpen(false)}
          title={`${selected.id} - ${title}`}
          description={formatMetricValue(selected.metric, unit)}
        >
          <CouplingMetricHistoryModal
            chipId={chipId}
            couplingId={selected.id}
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
