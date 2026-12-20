import { useMemo } from "react";

import type { ChipCanvasJumpTarget } from "@/components/canvas/ChipCanvasViewport";
import { useTopologyConfig } from "@/hooks/useTopologyConfig";
import { pickColor } from "@/lib/utils/color-scale";
import { getQubitGridPosition, type TopologyLayoutParams } from "@/lib/utils/grid-position";
import { buildQidToMux, type MuxGroupBox } from "@/lib/utils/mux-groups";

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

export interface QubitCanvasModel {
  rows: number;
  cols: number;
  /** Row-major cells; null for a position that holds no qubit. */
  cells: (QubitCanvasCell | null)[];
  byQid: Map<string, QubitCanvasCell>;
  muxGroups: MuxGroupBox[];
  /** Whether the topology asks for MUX boundaries and labels. */
  showMux: boolean;
  qidToMux: Map<number, number>;
}

const NO_MUX_GROUPS: MuxGroupBox[] = [];

type ModelInput = Pick<
  QubitMetricsGridProps,
  "metricData" | "colorScale" | "gridSize" | "topologyId"
>;

/**
 * Lay the qubits out as `QubitMetricsGrid` does: topology positions when the topology lists
 * them, else the legacy row-major ids of a `gridSize` square, colored by the same scale.
 */
export function useQubitCanvasModel({
  metricData,
  colorScale,
  gridSize = 8,
  topologyId,
}: ModelInput): QubitCanvasModel {
  const {
    muxSize = 2,
    hasMux = false,
    layoutType = "grid",
    showMuxBoundaries = false,
    qubits: topologyQubits,
    gridSize: topologyGridSize,
    muxGroups = NO_MUX_GROUPS,
  } = useTopologyConfig(topologyId) ?? {};

  return useMemo(() => {
    let rows: number;
    let cols: number;
    if (topologyQubits) {
      let maxRow = 0;
      let maxCol = 0;
      for (const pos of Object.values(topologyQubits)) {
        maxRow = Math.max(maxRow, pos.row);
        maxCol = Math.max(maxCol, pos.col);
      }
      rows = maxRow + 1;
      cols = maxCol + 1;
    } else {
      rows = cols = topologyGridSize ?? gridSize;
    }

    const data = metricData ?? {};
    const layoutParams: TopologyLayoutParams = {
      muxEnabled: hasMux,
      muxSize,
      gridSize: Math.max(rows, cols),
      layoutType,
    };

    // The first qid at a position wins, as in the grid.
    const qidAt = new Map<number, string>();
    const place = (qid: string, row: number, col: number) => {
      if (row < 0 || col < 0 || row >= rows || col >= cols) return;
      const index = row * cols + col;
      if (!qidAt.has(index)) qidAt.set(index, qid);
    };
    if (topologyQubits) {
      for (const [qid, pos] of Object.entries(topologyQubits)) place(qid, pos.row, pos.col);
    } else {
      for (const qid of Object.keys(data)) {
        const pos = getQubitGridPosition(qid, layoutParams);
        place(qid, pos.row, pos.col);
      }
      for (let index = 0; index < rows * cols && index < gridSize * gridSize; index++) {
        if (!qidAt.has(index)) qidAt.set(index, String(index));
      }
    }

    const values = Object.values(data)
      .map((m) => m.value)
      .filter((v): v is number => v !== null && v !== undefined);
    const autoMin = values.length > 0 ? Math.min(...values) : 0;
    const autoMax = values.length > 0 ? Math.max(...values) : 0;
    // A zero min and max means "fit the data".
    const useAuto = colorScale.min === 0 && colorScale.max === 0;
    const min = useAuto ? autoMin : colorScale.min;
    const max = useAuto ? autoMax : colorScale.max;

    const cells: (QubitCanvasCell | null)[] = Array.from({ length: rows * cols }, () => null);
    const byQid = new Map<string, QubitCanvasCell>();
    for (const [index, qid] of qidAt) {
      const metric = data[qid] ?? null;
      const value = metric?.value ?? null;
      const cell: QubitCanvasCell = {
        qid,
        row: Math.floor(index / cols),
        col: index % cols,
        metric,
        fill:
          value !== null && values.length > 0
            ? pickColor(value, min, max, colorScale.colors)
            : null,
      };
      cells[index] = cell;
      if (!byQid.has(qid)) byQid.set(qid, cell);
    }

    return {
      rows,
      cols,
      cells,
      byQid,
      muxGroups,
      showMux: hasMux && showMuxBoundaries,
      qidToMux: buildQidToMux(muxGroups),
    };
  }, [
    topologyQubits,
    topologyGridSize,
    gridSize,
    metricData,
    hasMux,
    muxSize,
    layoutType,
    showMuxBoundaries,
    muxGroups,
    colorScale,
  ]);
}

const MUX_QUERY = /^m(?:ux)?\s*-?\s*(\d+)$/i;
const QUBIT_QUERY = /^q?\s*-?\s*(\d+)$/i;

/**
 * Resolve a jump query: `MUX 3` or `m3` frames that MUX, `Q00`, `Q12`, or `143` selects the
 * qubit. A MUX with a single positioned member also selects that qubit.
 */
export function resolveQubitSearch(
  query: string,
  model: QubitCanvasModel,
): ChipCanvasJumpTarget | null {
  const trimmed = query.trim();
  const muxMatch = MUX_QUERY.exec(trimmed);
  if (muxMatch) {
    const muxId = Number(muxMatch[1]);
    const box = model.muxGroups.find((group) => group.muxId === muxId);
    if (!box) return null;
    const members = box.qids
      .map((qid) => model.byQid.get(String(qid)))
      .filter((cell): cell is QubitCanvasCell => cell !== undefined);
    return {
      kind: "region",
      bounds: {
        rowStart: box.minRow,
        rowEnd: box.maxRow,
        colStart: box.minCol,
        colEnd: box.maxCol,
      },
      select: members.length === 1 ? { row: members[0].row, col: members[0].col } : null,
    };
  }
  const qubitMatch = QUBIT_QUERY.exec(trimmed);
  if (qubitMatch) {
    const cell = model.byQid.get(String(Number(qubitMatch[1])));
    return cell ? { kind: "cell", cell: { row: cell.row, col: cell.col } } : null;
  }
  return null;
}
