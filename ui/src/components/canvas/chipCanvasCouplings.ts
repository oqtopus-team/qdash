import type { MuxGroupBox } from "@/lib/utils/mux-groups";

import type { ChipCanvasItem } from "./chipCanvasMath";
import type { ChipCanvasJumpTarget } from "./ChipCanvasViewport";

/** A coupling drawn at the midpoint between its two qubits. */
export interface CanvasCoupling {
  /** Displayed ID, `source-target` in the current direction. */
  id: string;
  source: number;
  target: number;
  /** Midpoint in cell units. */
  row: number;
  col: number;
}

/** Unordered key of a coupling, the same for both directions. */
export function couplingPairKey(a: number, b: number): string {
  return a < b ? `${a}-${b}` : `${b}-${a}`;
}

/**
 * Coupling pairs found in `source-target` IDs, one per unordered pair, in first-seen order.
 * Each keeps the direction it was first seen in, so data holding only `4-1` shows `4-1` in the
 * forward direction.
 */
export function pairsFromCouplingIds(ids: Iterable<string>): [number, number][] {
  const pairs = new Map<string, [number, number]>();
  for (const id of ids) {
    const [a, b] = id.split("-").map(Number);
    if (!Number.isInteger(a) || !Number.isInteger(b)) continue;
    const key = couplingPairKey(a, b);
    if (!pairs.has(key)) pairs.set(key, [a, b]);
  }
  return [...pairs.values()];
}

/**
 * Place topology-ordered pairs at their midpoints. `reversed` swaps each pair's direction, as
 * the grids' Forward/Reverse toggle does; `include` drops couplings the view hides.
 */
export function placeCouplings(
  pairs: readonly [number, number][],
  reversed: boolean,
  positionOf: (qid: number) => { row: number; col: number } | null,
  include: (id: string) => boolean = () => true,
): CanvasCoupling[] {
  const placed: CanvasCoupling[] = [];
  for (const [a, b] of pairs) {
    const posA = positionOf(a);
    const posB = positionOf(b);
    if (!posA || !posB) continue;
    const [source, target] = reversed ? [b, a] : [a, b];
    const id = `${source}-${target}`;
    if (!include(id)) continue;
    placed.push({
      id,
      source,
      target,
      row: (posA.row + posB.row) / 2,
      col: (posA.col + posB.col) / 2,
    });
  }
  return placed;
}

/** Selectable badges of the couplings; half sizes are fractions of a cell. */
export function couplingItems(
  couplings: readonly CanvasCoupling[],
  halfWidth: number,
  halfHeight: number,
): ChipCanvasItem[] {
  return couplings.map(({ id, row, col }) => ({ id, row, col, halfWidth, halfHeight }));
}

/** Longer queries name nothing on a chip; dropping them keeps matching cheap. */
const MAX_QUERY_LENGTH = 32;
// Queries are matched after whitespace is collapsed to single spaces, so every optional space
// is one character and the patterns cannot backtrack over long runs of whitespace.
const MUX_QUERY = /^m(?:ux)? ?-? ?(\d+)$/i;
const QUBIT_QUERY = /^q? ?-? ?(\d+)$/i;
const COUPLING_QUERY = /^q? ?(\d+) ?(?:-|_|→|->| ) ?q? ?(\d+)$/i;

interface ChipSearchOptions {
  muxGroups: readonly MuxGroupBox[];
  /** Item to select for a qubit, or null to frame its cell without selecting. */
  qubitItem?: (qid: number) => string | null;
  /** Cell of a qubit, or null when the chip has none. */
  qubitCell: (qid: number) => { row: number; col: number } | null;
  /** Item of a coupling in either direction, or null when it is not shown. */
  couplingItem?: (a: number, b: number) => string | null;
  /** Item to select when a MUX is framed, such as its only qubit. */
  muxSelection?: (box: MuxGroupBox) => string | null;
}

/**
 * Resolve a jump query on a chip canvas: `MUX 3` or `m3` frames a MUX, `0-1`, `1-0`, or
 * `Q0-Q1` selects a coupling, and `Q12` or `12` selects (or frames) a qubit.
 */
export function resolveChipCanvasSearch(
  query: string,
  { muxGroups, qubitItem, qubitCell, couplingItem, muxSelection }: ChipSearchOptions,
): ChipCanvasJumpTarget | null {
  const trimmed = query.trim().replace(/\s+/g, " ");
  if (trimmed.length > MAX_QUERY_LENGTH) return null;
  const mux = MUX_QUERY.exec(trimmed);
  if (mux) {
    const box = muxGroups.find((group) => group.muxId === Number(mux[1]));
    if (!box) return null;
    return {
      kind: "region",
      bounds: {
        rowStart: box.minRow,
        rowEnd: box.maxRow,
        colStart: box.minCol,
        colEnd: box.maxCol,
      },
      select: muxSelection?.(box) ?? null,
    };
  }
  const coupling = COUPLING_QUERY.exec(trimmed);
  if (coupling) {
    const id = couplingItem?.(Number(coupling[1]), Number(coupling[2])) ?? null;
    return id ? { kind: "item", id } : null;
  }
  const qubit = QUBIT_QUERY.exec(trimmed);
  if (qubit) {
    const qid = Number(qubit[1]);
    const id = qubitItem?.(qid) ?? null;
    if (id) return { kind: "item", id };
    const cell = qubitCell(qid);
    if (!cell) return null;
    return {
      kind: "region",
      bounds: { rowStart: cell.row, rowEnd: cell.row, colStart: cell.col, colEnd: cell.col },
      select: null,
    };
  }
  return null;
}
