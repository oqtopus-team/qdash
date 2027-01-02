import {
  type CSSProperties,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";

import { TriangleAlert } from "lucide-react";

import type { ExecutionGraphNode } from "@/schemas";

import { FigureImage } from "@/features/task-results/browse/FigureImage";
import {
  useFigureCacheScope,
  useResultScope,
} from "@/features/task-results/browse/useFigurePreviewUrl";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import type { FigurePreviewVariant, FigureSnapshot } from "@/lib/browse/figureRenditionCache";

import { type MatrixCellHit, matrixGridSide } from "./ExecutionMatrixCanvas";
import type { MatrixCell, QubitMatrix } from "./executionQubitMatrix";
import { cellFigureRequest, hasStarted } from "./matrixCellFigure";

const GAP = 8;

/** The state of one rendition of a cell's first figure, loaded while `enabled` and mounted. */
function useMatrixCellFigure(
  scopeKey: string,
  cell: MatrixCell,
  variant: FigurePreviewVariant,
  enabled: boolean,
): FigureSnapshot {
  // Keyed on the fields alone: the matrix is rebuilt on every poll, the cell's entry with it.
  const { taskId, status, elapsedTime } = cell;
  const request = useMemo(
    () => cellFigureRequest({ taskId, status, elapsedTime }, variant),
    [taskId, status, elapsedTime, variant],
  );
  const subscribe = useCallback(
    (onChange: () => void) =>
      enabled ? figurePreviewCache.subscribe(scopeKey, request, onChange) : () => undefined,
    [enabled, scopeKey, request],
  );
  return useSyncExternalStore(subscribe, () => figurePreviewCache.getSnapshot(scopeKey, request));
}

/**
 * The cells the pointer is likely to reach next from `cell` on the card of `nodeId`: its four
 * neighbours in the grid the card draws, which holds only the targets the filter keeps, and the
 * same target on the cards before and after it. Cells that have not started are left out.
 */
function cellsAround(
  nodeId: string,
  cell: MatrixCell,
  matrix: QubitMatrix,
  visibility: readonly boolean[] | null,
  callNodes: readonly ExecutionGraphNode[],
): MatrixCell[] {
  const qidIndex = matrix.qids.indexOf(cell.qid);
  if (qidIndex === -1) return [];
  const around: (MatrixCell | undefined)[] = [];

  const cells = matrix.byNode.get(nodeId);
  if (cells) {
    const visible = visibility
      ? matrix.qids.flatMap((_, index) => (visibility[index] ? [index] : []))
      : null;
    const slot = visible ? visible.indexOf(qidIndex) : qidIndex;
    const count = visible ? visible.length : matrix.qids.length;
    const side = matrixGridSide(count);
    const at = (candidate: number) => cells[visible ? visible[candidate] : candidate];
    if (slot % side > 0) around.push(at(slot - 1));
    if (slot % side < side - 1 && slot + 1 < count) around.push(at(slot + 1));
    if (slot - side >= 0) around.push(at(slot - side));
    if (slot + side < count) around.push(at(slot + side));
  }

  const position = callNodes.findIndex((node) => node.node_id === nodeId);
  for (const offset of [-1, 1]) {
    const sibling = callNodes[position + offset];
    if (sibling) around.push(matrix.byNode.get(sibling.node_id)?.[qidIndex]);
  }

  return around.filter((entry): entry is MatrixCell => entry !== undefined && hasStarted(entry));
}

/**
 * While a cell is hovered, loads the first figure of the cells around it. They queue behind the
 * hovered cell's own figure and behind anything on screen, so scanning a row never waits on them.
 */
function useMatrixHoverPrefetch(
  scopeKey: string,
  nodeId: string,
  cell: MatrixCell,
  matrix: QubitMatrix,
  visibility: readonly boolean[] | null,
  callNodes: readonly ExecutionGraphNode[],
): void {
  useEffect(() => {
    for (const neighbour of cellsAround(nodeId, cell, matrix, visibility, callNodes)) {
      figurePreviewCache.prefetch(scopeKey, cellFigureRequest(neighbour, "preview"));
    }
  }, [scopeKey, nodeId, cell, matrix, visibility, callNodes]);
}

interface Placement {
  left: number;
  top: number;
}

/**
 * Where a box of `size` goes for the cell at `anchor`: centred over the cell and above it, below
 * it when the top of the window is too close, and always `GAP` inside the viewport.
 */
export function placeMatrixPreview(
  anchor: MatrixCellHit["anchor"],
  size: { width: number; height: number },
  viewport: { width: number; height: number },
): Placement {
  const clamp = (value: number, max: number) => Math.max(GAP, Math.min(value, max));
  const above = anchor.top - GAP - size.height;
  const below = anchor.bottom + GAP;
  return {
    left: clamp(anchor.x - size.width / 2, viewport.width - size.width - GAP),
    top: clamp(above < GAP ? below : above, viewport.height - size.height - GAP),
  };
}

/** The cell's target, task, outcome and timing on one or two lines. */
function CellSummary({ cell, compact }: { cell: MatrixCell; compact: boolean }) {
  const details = (
    <>
      <span className={cell.status === "failed" ? "font-medium text-error" : ""}>
        {cell.status}
      </span>
      {cell.elapsedTime && <span className="tabular-nums">{cell.elapsedTime}</span>}
      {cell.warningCount > 0 && (
        <span className="inline-flex items-center gap-0.5 text-warning">
          <TriangleAlert className="h-3 w-3" aria-hidden="true" />
          {cell.warningCount}
        </span>
      )}
    </>
  );
  if (compact) {
    return (
      <>
        <div className="flex items-center gap-1.5 whitespace-nowrap font-medium">
          <span className="font-mono text-base-content/65">Q{cell.qid}</span>
          <span>{cell.name}</span>
        </div>
        <div className="mt-0.5 flex items-center gap-1.5 whitespace-nowrap font-mono text-[11px] text-base-content/55">
          {details}
        </div>
      </>
    );
  }
  return (
    <div className="flex items-center gap-1.5 whitespace-nowrap">
      <span className="font-mono text-base-content/65">Q{cell.qid}</span>
      <span className="min-w-0 truncate font-medium">{cell.name}</span>
      <span className="ml-auto flex shrink-0 items-center gap-1.5 font-mono text-[11px] text-base-content/55">
        {details}
      </span>
    </div>
  );
}

interface MatrixCellHoverPreviewProps {
  hit: MatrixCellHit;
  /** The call whose card the cell is on. */
  nodeId: string;
  matrix: QubitMatrix;
  /** Which targets the filter keeps, by index in `matrix.qids`; null keeps them all. */
  visibility?: readonly boolean[] | null;
  /** The calls drawn, in the graph's order, for the cards before and after this one. */
  callNodes: readonly ExecutionGraphNode[];
}

/**
 * The cell under the pointer, described over the page with the first figure of its task. The
 * thumbnail stands in until the larger image arrives; both come from the shared figure cache, so
 * a cell hovered again shows at once. A task without a figure, or one that has not started, gets
 * the description alone.
 */
export function MatrixCellHoverPreview({
  hit: { cell, anchor },
  nodeId,
  matrix,
  visibility = null,
  callNodes,
}: MatrixCellHoverPreviewProps) {
  const scope = useResultScope();
  useFigureCacheScope(scope);
  const wantsFigure = hasStarted(cell);
  const enlarged = useMatrixCellFigure(scope.key, cell, "preview", wantsFigure);
  const thumbnail = useMatrixCellFigure(scope.key, cell, "thumbnail", wantsFigure);
  // A thumbnail the API lacks says the larger rendition is missing too, without waiting for it.
  const shown =
    enlarged.status !== "ready" && (thumbnail.status === "ready" || thumbnail.status === "missing")
      ? thumbnail
      : enlarged;
  const hasFigure = wantsFigure && (shown.status === "loading" || shown.status === "ready");
  useMatrixHoverPrefetch(scope.key, nodeId, cell, matrix, visibility, callNodes);

  const boxRef = useRef<HTMLDivElement>(null);
  const [placement, setPlacement] = useState<Placement | null>(null);
  useLayoutEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const { width, height } = box.getBoundingClientRect();
    setPlacement(
      placeMatrixPreview(
        anchor,
        { width, height },
        { width: window.innerWidth, height: window.innerHeight },
      ),
    );
    // The box is measured again when its content changes size: another cell, or a figure arriving.
  }, [anchor, cell, hasFigure]);

  const style: CSSProperties = placement ?? { visibility: "hidden" };
  return createPortal(
    <div
      ref={boxRef}
      role="tooltip"
      data-testid="matrix-cell-preview"
      style={style}
      // Above the expanded matrix dialog (z-[1200]) too, so its cells get the same quick look.
      className={`pointer-events-none fixed z-[1300] overflow-hidden border border-base-300 bg-base-100 text-xs ${
        hasFigure ? "w-[320px] rounded-box shadow-lg" : "rounded-field px-2 py-1 shadow-sm"
      }`}
    >
      {hasFigure ? (
        <>
          <div className="border-b border-base-300/60 px-2.5 py-1.5">
            <CellSummary cell={cell} compact={false} />
          </div>
          <div className="h-48 bg-base-100 p-1.5" data-testid="matrix-cell-figure">
            <FigureImage figure={shown} alt={`Figure 1 of ${cell.name} on Q${cell.qid}`} />
          </div>
        </>
      ) : (
        <CellSummary cell={cell} compact />
      )}
    </div>,
    document.body,
  );
}
