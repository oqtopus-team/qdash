import { useMemo } from "react";

import { resolveChipCanvasSearch } from "@/components/canvas/chipCanvasCouplings";
import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import type { ChipCanvasJumpTarget } from "@/components/canvas/ChipCanvasViewport";
import { useChipCanvasLayout, type ChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import { pickColor } from "@/lib/utils/color-scale";

import type { MetricValue, QubitMetricsGridProps } from "./QubitMetricsGrid";

interface QubitCanvasCell {
  qid: string;
  row: number;
  col: number;
  /** The qubit's value, or null when the metric has none for it. */
  metric: MetricValue | null;
  /** Color-scale fill, or null without a value. */
  fill: string | null;
}

export interface QubitCanvasModel extends ChipCanvasLayout {
  /** Row-major cells; null for a position that holds no qubit. */
  cells: (QubitCanvasCell | null)[];
  byQid: Map<string, QubitCanvasCell>;
  items: ChipCanvasItem[];
}

type ModelInput = Pick<
  QubitMetricsGridProps,
  "metricData" | "colorScale" | "gridSize" | "topologyId"
>;

/**
 * Lay the qubits out as `QubitMetricsGrid` does and color them by the same scale; every qubit
 * cell is a selectable canvas item keyed by its qid.
 */
export function useQubitCanvasModel({
  metricData,
  colorScale,
  gridSize = 8,
  topologyId,
}: ModelInput): QubitCanvasModel {
  const dataQids = useMemo(() => Object.keys(metricData ?? {}), [metricData]);
  const layout = useChipCanvasLayout(topologyId, gridSize, dataQids);

  return useMemo(() => {
    const data = metricData ?? {};
    const values = Object.values(data)
      .map((m) => m.value)
      .filter((v): v is number => v !== null && v !== undefined);
    // A zero min and max means "fit the data".
    const useAuto = colorScale.min === 0 && colorScale.max === 0;
    const min = useAuto ? Math.min(...values) : colorScale.min;
    const max = useAuto ? Math.max(...values) : colorScale.max;

    const cells: (QubitCanvasCell | null)[] = [];
    const byQid = new Map<string, QubitCanvasCell>();
    const items: ChipCanvasItem[] = [];
    layout.qidAt.forEach((qid, index) => {
      if (qid === undefined) {
        cells.push(null);
        return;
      }
      const metric = data[qid] ?? null;
      const value = metric?.value ?? null;
      const cell: QubitCanvasCell = {
        qid,
        row: Math.floor(index / layout.cols),
        col: index % layout.cols,
        metric,
        fill:
          value !== null && values.length > 0
            ? pickColor(value, min, max, colorScale.colors)
            : null,
      };
      cells.push(cell);
      if (!byQid.has(qid)) {
        byQid.set(qid, cell);
        items.push({ id: qid, row: cell.row, col: cell.col, halfWidth: 0.5, halfHeight: 0.5 });
      }
    });
    return { ...layout, cells, byQid, items };
  }, [layout, metricData, colorScale]);
}

/**
 * Resolve a jump query: `MUX 3` or `m3` frames that MUX, `Q00`, `Q12`, or `143` selects the
 * qubit. A MUX with a single positioned member also selects that qubit.
 */
export function resolveQubitSearch(
  query: string,
  model: QubitCanvasModel,
): ChipCanvasJumpTarget | null {
  return resolveChipCanvasSearch(query, {
    muxGroups: model.muxGroups,
    qubitItem: (qid) => (model.byQid.has(String(qid)) ? String(qid) : null),
    qubitCell: () => null,
    muxSelection: (box) => {
      const members = box.qids.filter((qid) => model.byQid.has(String(qid)));
      return members.length === 1 ? String(members[0]) : null;
    },
  });
}
