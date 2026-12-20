import { useMemo } from "react";

import { useTopologyConfig } from "@/hooks/useTopologyConfig";
import { getQubitGridPosition, type TopologyLayoutParams } from "@/lib/utils/grid-position";
import { buildQidToMux, type MuxGroupBox } from "@/lib/utils/mux-groups";

interface CellPosition {
  row: number;
  col: number;
}

export interface ChipCanvasLayout {
  rows: number;
  cols: number;
  /** Row-major qubit ID of each cell; undefined for a position that holds no qubit. */
  qidAt: (string | undefined)[];
  /**
   * Position of a qubit: from the topology, else computed like the DOM grids. It answers for
   * any ID, even one the chip does not have; use `cellOf` to look up a qubit that is shown.
   */
  positionOf: (qid: string | number) => CellPosition | null;
  /** Cell of a qubit placed on this chip, or null for an ID the chip does not show. */
  cellOf: (qid: string | number) => CellPosition | null;
  /** Coupling pairs in topology order, or null when the topology lists none. */
  topologyCouplings: [number, number][] | null;
  muxGroups: MuxGroupBox[];
  /** Whether the topology asks for MUX boundaries and labels. */
  showMux: boolean;
  qidToMux: Map<number, number>;
}

const NO_MUX_GROUPS: MuxGroupBox[] = [];

function numericQid(qid: string | number): number {
  return typeof qid === "number" ? qid : parseInt(qid.replace(/\D/g, ""), 10);
}

/**
 * Qubit layout of a chip canvas, placed as the DOM chip grids place it: topology positions
 * when the topology lists them, else the row-major (or legacy MUX block) layout of a square
 * `gridSize` chip. `dataQids` adds qubits that appear only in the data.
 */
export function useChipCanvasLayout(
  topologyId: string,
  gridSize: number,
  dataQids: readonly string[],
): ChipCanvasLayout {
  const {
    muxSize = 2,
    hasMux = false,
    layoutType = "grid",
    showMuxBoundaries = false,
    qubits: topologyQubits,
    couplings,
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

    const layoutParams: TopologyLayoutParams = {
      muxEnabled: hasMux,
      muxSize,
      gridSize: Math.max(rows, cols),
      layoutType,
    };
    const positionOf = (qid: string | number): CellPosition | null => {
      const numeric = numericQid(qid);
      if (!Number.isFinite(numeric)) return null;
      return topologyQubits?.[numeric] ?? getQubitGridPosition(numeric, layoutParams);
    };

    // The first qid at a position wins, as in the DOM grids.
    const qidAt: (string | undefined)[] = Array.from({ length: rows * cols }, () => undefined);
    const place = (qid: string) => {
      const pos = positionOf(qid);
      if (!pos || pos.row < 0 || pos.col < 0 || pos.row >= rows || pos.col >= cols) return;
      const index = pos.row * cols + pos.col;
      qidAt[index] ??= qid;
    };
    if (topologyQubits) {
      Object.keys(topologyQubits).forEach(place);
      dataQids.forEach(place);
    } else {
      dataQids.forEach(place);
      for (let index = 0; index < rows * cols; index++) qidAt[index] ??= String(index);
    }

    // Keyed by the numeric ID, so "Q05", "5", and 5 find the same qubit.
    const cellByQid = new Map<number, CellPosition>();
    qidAt.forEach((qid, index) => {
      const numeric = qid === undefined ? NaN : numericQid(qid);
      if (Number.isFinite(numeric) && !cellByQid.has(numeric)) {
        cellByQid.set(numeric, { row: Math.floor(index / cols), col: index % cols });
      }
    });
    const cellOf = (qid: string | number): CellPosition | null =>
      cellByQid.get(numericQid(qid)) ?? null;

    return {
      rows,
      cols,
      qidAt,
      positionOf,
      cellOf,
      topologyCouplings: couplings && couplings.length > 0 ? couplings : null,
      muxGroups,
      showMux: hasMux && showMuxBoundaries,
      qidToMux: buildQidToMux(muxGroups),
    };
  }, [
    topologyQubits,
    topologyGridSize,
    gridSize,
    dataQids,
    hasMux,
    muxSize,
    layoutType,
    showMuxBoundaries,
    couplings,
    muxGroups,
  ]);
}
