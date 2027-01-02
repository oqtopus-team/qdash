import { useCallback, useMemo, useState, useSyncExternalStore } from "react";

import { ArrowUpRight, ChevronLeft, ChevronRight, GitBranch, X } from "lucide-react";

import type { ExecutionGraphNode } from "@/schemas";

import type { CellFigure } from "@/components/canvas/cellFigure";
import { canvasFont, traceRoundedRect } from "@/components/canvas/chipCanvasDraw";
import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import {
  ChipCanvasViewport,
  type ChipCanvasFrame,
  type ChipCanvasJumpTarget,
} from "@/components/canvas/ChipCanvasViewport";
import {
  drawFigureCard,
  drawFigureLabel,
  drawFigureStatusMark,
  drawStatusGlyph,
  taskStatusColors,
} from "@/components/canvas/taskCanvasDraw";
import { useCanvasFigureCache } from "@/components/canvas/useCanvasFigureCache";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { FigureImage } from "@/features/task-results/browse/FigureImage";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import type { FigurePreviewVariant, FigureSnapshot } from "@/lib/browse/figureRenditionCache";

import { DagMatrixFilter } from "./ExecutionDagControls";
import { matrixLabel } from "./ExecutionDagNodes";
import { matrixGridSide } from "./ExecutionMatrixCanvas";
import type { MuxQubitGroup } from "./executionQubitFilter";
import type { MatrixCell, QubitMatrix } from "./executionQubitMatrix";
import { cellFigureRequest, hasStarted } from "./matrixCellFigure";

/** Smallest on-screen cell side (CSS px) at which a figure thumbnail is fetched and drawn. */
const FIGURE_MIN_PX = 24;

const NO_CELLS: readonly (MatrixCell | undefined)[] = [];
const MISSING_FIGURE: FigureSnapshot = { status: "missing" };

const formatCount = (value: number) => value.toLocaleString("en-US");

function cellFillOf(
  status: string | undefined,
  colors: CanvasThemeColors,
): { fill: string; content: string; alpha: number } {
  switch (status) {
    case "completed":
      return { ...taskStatusColors("completed", colors), alpha: 0.72 };
    case "failed":
      return { ...taskStatusColors("failed", colors), alpha: 1 };
    case "running":
      return { fill: colors.info, content: colors.infoContent, alpha: 0.92 };
    case "scheduled":
      return { fill: colors.warning, content: colors.warningContent, alpha: 0.9 };
    case "cancelled":
      return { fill: colors.baseContent, content: colors.base100, alpha: 0.3 };
    case "skipped":
      return { fill: colors.baseContent, content: colors.base100, alpha: 0.2 };
    default:
      return { fill: colors.base300, content: colors.baseContent, alpha: 0.8 };
  }
}

function cellFigureOf(cell: MatrixCell | undefined): CellFigure | null {
  if (!cell || !hasStarted(cell)) return null;
  return {
    kind: "thumbnail",
    key: `thumbnail:${cell.taskId}:${cell.status}:${cell.elapsedTime ?? ""}`,
    taskId: cell.taskId,
  };
}

function deviceScale(ctx: CanvasRenderingContext2D): number {
  return ctx.getTransform?.()?.a || 1;
}

function formatTargetLabel(qid: string): string {
  return qid.includes("-") ? qid : `Q${qid}`;
}

function statusBadgeClass(status: string): string {
  switch (status) {
    case "completed":
      return "badge-success";
    case "failed":
      return "badge-error";
    case "running":
      return "badge-info";
    case "scheduled":
      return "badge-warning";
    default:
      return "badge-ghost";
  }
}

function useCellFigureSnapshot(
  scopeKey: string | null,
  cell: MatrixCell,
  variant: FigurePreviewVariant,
  enabled: boolean,
): FigureSnapshot {
  const { taskId, status, elapsedTime } = cell;
  const request = useMemo(
    () => cellFigureRequest({ taskId, status, elapsedTime }, variant),
    [taskId, status, elapsedTime, variant],
  );
  const subscribe = useCallback(
    (onChange: () => void) =>
      enabled && scopeKey !== null
        ? figurePreviewCache.subscribe(scopeKey, request, onChange)
        : () => undefined,
    [enabled, scopeKey, request],
  );
  return useSyncExternalStore(subscribe, () =>
    enabled && scopeKey !== null
      ? figurePreviewCache.getSnapshot(scopeKey, request)
      : MISSING_FIGURE,
  );
}

/** Match a jump query like `Q4`, `4`, `0-1`, or reversed `1-0` to a visible item ID. */
function findJumpTarget(
  rawQuery: string,
  itemIds: ReadonlySet<string>,
): ChipCanvasJumpTarget | null {
  const normalized = rawQuery.trim();
  if (!normalized) return null;
  const stripped = normalized.replace(/^[qQ]\s*/, "");
  if (itemIds.has(normalized)) return { kind: "item", id: normalized };
  if (itemIds.has(stripped)) return { kind: "item", id: stripped };
  const dash = stripped.indexOf("-");
  if (dash > 0 && dash < stripped.length - 1) {
    const reversed = `${stripped.slice(dash + 1)}-${stripped.slice(0, dash)}`;
    if (itemIds.has(reversed)) return { kind: "item", id: reversed };
  }
  return null;
}

interface SelectedCellAsideProps {
  cell: MatrixCell;
  taskName: string;
  figureScopeKey: string | null;
  onOpenDetails: () => void;
  onFocusQid?: () => void;
  onClose: () => void;
}

function SelectedCellAside({
  cell,
  taskName,
  figureScopeKey,
  onOpenDetails,
  onFocusQid,
  onClose,
}: SelectedCellAsideProps) {
  const canLoadFigure = figureScopeKey !== null && hasStarted(cell);
  const thumb = useCellFigureSnapshot(figureScopeKey, cell, "thumbnail", canLoadFigure);
  const preview = useCellFigureSnapshot(figureScopeKey, cell, "preview", canLoadFigure);
  const figure: FigureSnapshot =
    preview.status === "ready"
      ? preview
      : thumb.status === "ready"
        ? thumb
        : thumb.status === "loading" || preview.status === "loading"
          ? { status: "loading" }
          : preview;
  const showFigure = canLoadFigure && figure.status !== "missing";

  return (
    <aside
      aria-label={`${formatTargetLabel(cell.qid)} preview`}
      className="flex h-full flex-col rounded-box border border-base-300 bg-base-100 p-3"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="font-mono text-sm font-semibold">{formatTargetLabel(cell.qid)}</span>
            <span className={`badge badge-soft badge-xs ${statusBadgeClass(cell.status)}`}>
              {cell.status}
            </span>
          </div>
          <p className="mt-0.5 truncate text-xs text-base-content/65" title={taskName}>
            {taskName}
            {cell.elapsedTime ? ` · ${cell.elapsedTime}` : ""}
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-xs btn-circle shrink-0"
          aria-label="Clear target selection"
          onClick={onClose}
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>

      {showFigure && (
        <div className="mt-3 aspect-[4/3] overflow-hidden rounded-field border border-base-300 bg-base-200/40">
          <FigureImage
            figure={figure}
            alt={`${taskName} on ${formatTargetLabel(cell.qid)}`}
            showReason
          />
        </div>
      )}

      {cell.warningCount > 0 && (
        <p className="mt-2 text-xs text-warning">
          {cell.warningCount} {cell.warningCount === 1 ? "warning" : "warnings"}
        </p>
      )}

      <div className="mt-auto flex flex-col gap-2 pt-3">
        {onFocusQid && (
          <button type="button" className="btn btn-soft btn-sm w-full" onClick={onFocusQid}>
            <GitBranch className="h-3.5 w-3.5" data-icon="inline-start" aria-hidden="true" />
            View {formatTargetLabel(cell.qid)} flow
          </button>
        )}
        <button type="button" className="btn btn-primary btn-sm w-full" onClick={onOpenDetails}>
          Open details
          <ArrowUpRight className="h-3.5 w-3.5" data-icon="inline-end" aria-hidden="true" />
        </button>
      </div>
    </aside>
  );
}

interface ExecutionMatrixModalProps {
  /** The call whose matrix is expanded; null keeps the dialog closed. */
  node: ExecutionGraphNode | null;
  /** The calls with a matrix, in the graph's order, for stepping from one to the next. */
  calls: readonly ExecutionGraphNode[];
  onSelectNode: (nodeId: string) => void;
  onClose: () => void;
  matrix: QubitMatrix;
  /** Which targets the filter keeps, by index in `matrix.qids`; null keeps them all. */
  visibility: readonly boolean[] | null;
  query: string;
  onQueryChange: (query: string) => void;
  failedOnly: boolean;
  onFailedOnlyChange: (failedOnly: boolean) => void;
  muxGroups?: readonly MuxQubitGroup[];
  selectedQid: string | null;
  figureScopeKey: string | null;
  onSelectCell: (nodeId: string, cell: MatrixCell) => void;
  onFocusQid?: (qid: string) => void;
}

/**
 * Interactive pan/zoom canvas dialog for inspecting one call's full target matrix, matching the
 * Topology canvas experience (wheel/pinch zoom, drag pan, minimap, search jump, on-demand cell
 * thumbnails and previews, and a side preview card). Stepping through calls keeps the dialog open;
 * opening a cell's details closes the dialog and opens the page's preview sidebar.
 */
export function ExecutionMatrixModal({ node, ...props }: ExecutionMatrixModalProps) {
  if (!node) return null;
  return <ExpandedMatrixDialog node={node} {...props} />;
}

function ExpandedMatrixDialog({
  node,
  calls,
  onSelectNode,
  onClose,
  matrix,
  visibility,
  query,
  onQueryChange,
  failedOnly,
  onFailedOnlyChange,
  muxGroups = [],
  selectedQid,
  figureScopeKey,
  onSelectCell,
  onFocusQid,
}: ExecutionMatrixModalProps & { node: ExecutionGraphNode }) {
  // The dialog has no trigger element, so Radix cannot return the focus itself.
  const [returnFocus] = useState(() =>
    document.activeElement instanceof HTMLElement ? document.activeElement : null,
  );
  const [pickedQid, setPickedQid] = useState<string | null>(selectedQid);
  const figures = useCanvasFigureCache();

  const cells = matrix.byNode.get(node.node_id) ?? NO_CELLS;

  const visibleIndices = useMemo(() => {
    if (!visibility) return matrix.qids.map((_, i) => i);
    const indices: number[] = [];
    for (let i = 0; i < matrix.qids.length; i++) {
      if (visibility[i]) indices.push(i);
    }
    return indices;
  }, [matrix.qids, visibility]);

  const cols = matrixGridSide(visibleIndices.length);
  const rows = Math.max(1, Math.ceil(visibleIndices.length / cols));

  const { items, itemIds, cellByQid } = useMemo(() => {
    const nextItems: ChipCanvasItem[] = [];
    const nextIds = new Set<string>();
    const nextCells = new Map<string, MatrixCell>();
    for (let slot = 0; slot < visibleIndices.length; slot++) {
      const origIndex = visibleIndices[slot];
      const qid = matrix.qids[origIndex];
      const entry = cells[origIndex];
      nextItems.push({
        id: qid,
        row: Math.floor(slot / cols),
        col: slot % cols,
        halfWidth: 0.5,
        halfHeight: 0.5,
      });
      nextIds.add(qid);
      if (entry) nextCells.set(qid, entry);
    }
    return { items: nextItems, itemIds: nextIds, cellByQid: nextCells };
  }, [visibleIndices, matrix.qids, cells, cols]);

  const activeSelectedId = pickedQid !== null && itemIds.has(pickedQid) ? pickedQid : null;
  const selectedCell = activeSelectedId !== null ? (cellByQid.get(activeSelectedId) ?? null) : null;

  const draw = useCallback(
    (frame: ChipCanvasFrame) => {
      figures.beginFrame();
      const { ctx, visible, lod, cellPx, colors, cellOrigin } = frame;
      if (visible) {
        const radius = cellPx >= 12 ? cellPx * 0.14 : 0;
        const dpr = deviceScale(ctx);
        let drawFigures = figureScopeKey !== null && cellPx >= FIGURE_MIN_PX;
        if (drawFigures) {
          let visibleFigures = 0;
          for (let row = visible.rowStart; row <= visible.rowEnd && drawFigures; row++) {
            for (let col = visible.colStart; col <= visible.colEnd; col++) {
              const slot = row * cols + col;
              if (slot >= visibleIndices.length) continue;
              if (cellFigureOf(cells[visibleIndices[slot]]) !== null) {
                visibleFigures += 1;
                if (visibleFigures > figures.maxEntries) {
                  drawFigures = false;
                  break;
                }
              }
            }
          }
        }
        for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
          for (let col = visible.colStart; col <= visible.colEnd; col++) {
            const slot = row * cols + col;
            if (slot >= visibleIndices.length) continue;
            const origIndex = visibleIndices[slot];
            const qid = matrix.qids[origIndex];
            const entry = cells[origIndex];
            const { x, y } = cellOrigin(row, col);
            traceRoundedRect(ctx, x, y, cellPx, cellPx, radius);

            const figure = drawFigures ? cellFigureOf(entry) : null;
            const image = figure ? figures.getImage(figure, cellPx * dpr, cellPx * dpr) : null;

            if (image && entry) {
              const inset = Math.min(cellPx * 0.04, 4);
              drawFigureCard(
                ctx,
                image,
                { x, y, width: cellPx, height: cellPx, radius },
                colors,
                figures,
              );
              if (lod !== "overview") {
                const fontPx = Math.min(cellPx * 0.15, 12);
                drawFigureLabel(ctx, formatTargetLabel(qid), x + inset, y + inset, fontPx, colors);
              }
              drawFigureStatusMark(
                ctx,
                entry.status,
                x + cellPx - inset,
                y + cellPx - inset,
                Math.min(cellPx * 0.16, 14),
                colors,
              );
              continue;
            }

            const paint = cellFillOf(entry?.status, colors);
            ctx.globalAlpha = paint.alpha;
            ctx.fillStyle = paint.fill;
            ctx.fill();
            ctx.globalAlpha = 1;

            if (lod !== "overview") {
              const pad = cellPx * 0.08;
              ctx.fillStyle = paint.content;
              ctx.font = canvasFont(cellPx * 0.17);
              ctx.textAlign = "left";
              ctx.textBaseline = "top";
              ctx.fillText(formatTargetLabel(qid), x + pad, y + pad, cellPx - pad * 2);
              if (entry) {
                drawStatusGlyph(
                  ctx,
                  entry.status,
                  x + cellPx - pad,
                  y + cellPx - pad * 0.5,
                  cellPx * 0.22,
                  paint.content,
                );
                if (lod === "detail") {
                  ctx.globalAlpha = 0.85;
                  ctx.font = canvasFont(cellPx * 0.12);
                  ctx.textAlign = "center";
                  ctx.textBaseline = "middle";
                  ctx.fillText(entry.status, x + cellPx / 2, y + cellPx / 2, cellPx - pad * 2);
                  ctx.globalAlpha = 1;
                }
              }
            }
          }
        }
      }
      figures.endFrame();
    },
    [figures, figureScopeKey, cols, visibleIndices, matrix.qids, cells],
  );

  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) => {
      const slot = row * cols + col;
      if (slot >= visibleIndices.length) return null;
      const entry = cells[visibleIndices[slot]];
      return cellFillOf(entry?.status, colors).fill;
    },
    [cols, visibleIndices, cells],
  );

  const describeTarget = useCallback(
    (qid: string) => {
      const entry = cellByQid.get(qid);
      const target = formatTargetLabel(qid);
      if (!entry) return `${target} · pending`;
      const parts = [target, entry.status];
      if (entry.elapsedTime) parts.push(entry.elapsedTime);
      if (entry.warningCount > 0) {
        parts.push(`${entry.warningCount} ${entry.warningCount === 1 ? "warning" : "warnings"}`);
      }
      return parts.join(" · ");
    },
    [cellByQid],
  );

  const position = calls.findIndex((call) => call.node_id === node.node_id);
  const step = (direction: 1 | -1) => {
    const count = calls.length;
    if (count === 0) return;
    const next =
      position === -1 ? (direction === 1 ? 0 : count - 1) : (position + direction + count) % count;
    onSelectNode(calls[next].node_id);
  };

  const openDetails = (cell: MatrixCell) => {
    onSelectCell(node.node_id, cell);
    onClose();
  };

  const filterBar = (
    <DagMatrixFilter
      query={query}
      onQueryChange={onQueryChange}
      qubitCount={matrix.qids.length}
      matchedCount={visibility ? visibility.filter(Boolean).length : null}
      failedCount={matrix.failedQids.size}
      failedOnly={failedOnly}
      onFailedOnlyChange={onFailedOnlyChange}
      muxGroups={muxGroups}
    />
  );

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        className="w-[min(94vw,1200px)] max-w-none p-4 sm:p-5"
        onCloseAutoFocus={(event) => {
          if (!returnFocus?.isConnected) return;
          event.preventDefault();
          returnFocus.focus({ preventScroll: true });
        }}
      >
        <div className="flex items-center gap-2">
          {calls.length > 1 && (
            <div className="flex shrink-0 items-center">
              <button
                type="button"
                className="btn btn-ghost btn-xs btn-square h-6 w-6"
                aria-label="Previous call"
                onClick={() => step(-1)}
              >
                <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-xs btn-square h-6 w-6"
                aria-label="Next call"
                onClick={() => step(1)}
              >
                <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>
          )}
          <DialogTitle className="min-w-0 truncate text-base font-medium" title={node.label}>
            {node.task_name}
          </DialogTitle>
          <div className="flex min-w-0 shrink-0 items-center gap-1.5 text-xs tabular-nums text-base-content/70">
            <span>
              {formatCount(node.completed)}/{formatCount(node.total)}
            </span>
            {node.failed > 0 && (
              <span className="badge badge-error badge-soft badge-xs">{node.failed} failed</span>
            )}
            {node.elapsed_time && (
              <span className="font-mono text-base-content/55">
                <span className="sr-only">Elapsed </span>
                {node.elapsed_time}
              </span>
            )}
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-xs btn-circle ml-auto shrink-0"
            aria-label="Close expanded matrix"
            onClick={onClose}
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
        <DialogDescription className="sr-only">
          Interactive pan and zoom canvas for {node.task_name}. Drag to pan, scroll or double click
          to zoom into cell figures, and select a target to inspect or open its task details.
        </DialogDescription>

        {visibleIndices.length === 0 ? (
          <div className="mt-3 flex flex-col gap-3">
            {filterBar}
            <div className="flex min-h-[360px] items-center justify-center rounded-box border border-dashed border-base-300 text-sm text-base-content/60">
              No targets match the current filter
            </div>
          </div>
        ) : (
          <ChipCanvasViewport
            rows={rows}
            cols={cols}
            ariaLabel={`${matrixLabel(node)}, expanded`}
            draw={draw}
            items={items}
            selectedId={activeSelectedId}
            onSelectedIdChange={setPickedQid}
            onItemActivate={(id, source) => {
              if (source !== "keyboard") return false;
              const cell = cellByQid.get(id);
              if (!cell) return false;
              openDetails(cell);
              return true;
            }}
            getMinimapCellFill={getMinimapCellFill}
            renderTooltip={describeTarget}
            describeItem={describeTarget}
            onSearch={(search) => findJumpTarget(search, itemIds)}
            searchLabel="Jump to target"
            searchPlaceholder="Q12 or 0-1"
            toolbarExtra={filterBar}
            allowFullscreen={false}
            aside={
              selectedCell && (
                <SelectedCellAside
                  cell={selectedCell}
                  taskName={node.task_name}
                  figureScopeKey={figureScopeKey}
                  onOpenDetails={() => openDetails(selectedCell)}
                  onFocusQid={
                    onFocusQid
                      ? () => {
                          onFocusQid(selectedCell.qid);
                          onClose();
                        }
                      : undefined
                  }
                  onClose={() => setPickedQid(null)}
                />
              )
            }
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
