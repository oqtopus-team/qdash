import { useEffect, useMemo, useReducer, useRef, useState, type MouseEvent } from "react";

import {
  devicePixelRatio,
  prepareHiDpiCanvas,
  traceRoundedRect,
} from "@/components/canvas/chipCanvasDraw";
import {
  type CanvasThemeColors,
  useCanvasThemeColors,
} from "@/components/canvas/useCanvasThemeColors";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import type { FigureRequest } from "@/lib/browse/figureRenditionCache";
import { monoFontFamily } from "@/lib/fonts";

import type { MatrixCell } from "./executionQubitMatrix";
import { useSettledTransform } from "./flowViewport";
import {
  cellFigureRequest,
  decodedFigureImage,
  hasStarted,
  isDrawableImage,
} from "./matrixCellFigure";

function formatTargetLabel(qid: string): string {
  return qid.includes("-") ? qid : `Q${qid}`;
}

/** Reversed direction of a directed coupling (e.g. `1-0` -> `0-1`), or null for non-couplings. */
function reversedCoupling(target: string): string | null {
  const dash = target.indexOf("-");
  if (dash <= 0 || dash === target.length - 1) return null;
  return `${target.slice(dash + 1)}-${target.slice(0, dash)}`;
}

/**
 * Finds the visible slot matching `target`, preferring an exact ID match and falling back to the
 * reversed coupling direction only when the exact target is absent.
 */
export function resolveSelectedSlot(
  visibleIndices: readonly number[],
  qids: readonly string[],
  target: string | null,
): number {
  if (target === null) return -1;
  const reversed = reversedCoupling(target);
  let fallback = -1;
  for (let slot = 0; slot < visibleIndices.length; slot++) {
    const qid = qids[visibleIndices[slot]];
    if (qid === target) return slot;
    if (fallback < 0 && reversed !== null && qid === reversed) fallback = slot;
  }
  return fallback;
}

/** A card's matrix is drawn in a square of this many CSS pixels. */
const MATRIX_CANVAS_SIZE = 192;
/** Cells at least this far apart are wide enough for their qubit's name. */
const LABEL_MIN_PITCH = 26;
const RING_WIDTH = 2;
/**
 * Once a cell is at least this many screen pixels wide, at the flow's zoom, each shows its task's
 * first figure. Filtered grids up to 7 by 7 (49 qubits) show them at once; 64 qubits from ~1.15x,
 * 100 qubits from ~1.4x, 144 qubits from ~1.7x, and even an unfiltered 1024 qubit card from ~4.8x
 * (with viewport culling capping subscriptions to the cells actually on screen).
 */
const THUMBNAIL_MIN_SCREEN_CELL = 24;
/** Space between a thumbnail and the edge of its cell. */
const THUMBNAIL_INSET = 2;
const THUMBNAIL_LABEL_PX = 9;
/** Cells this close outside the browser window still count as on screen. */
const VIEWPORT_MARGIN = 16;
/** Safety cap on concurrent thumbnail subscriptions per card (also used without layout in tests). */
const MAX_SUBSCRIBED_SLOTS_PER_CARD = 120;
/** Zooming in sharpens the backing store up to this many pixels per CSS pixel for on-screen cards. */
const MAX_BACKING_RATIO = 8;

/** The cell under the pointer, with where it is on screen for a tooltip. */
export interface MatrixCellHit {
  cell: MatrixCell;
  anchor: { x: number; top: number; bottom: number };
}

interface MatrixGeometry {
  /** Cells per row and per column. */
  side: number;
  /** Distance from one cell's corner to the next. */
  pitch: number;
  /** Space between a cell and the edge of its pitch. */
  inset: number;
  /** Side of a cell. */
  cell: number;
}

/** Cells per row and per column of a square grid of `count` cells, the last row partly filled. */
export function matrixGridSide(count: number): number {
  return Math.max(1, Math.ceil(Math.sqrt(count)));
}

/**
 * The square grid of `count` cells in a canvas `size` CSS pixels wide: as many across as down,
 * the last row partly filled.
 */
function matrixGeometry(count: number, size: number): MatrixGeometry {
  const side = matrixGridSide(count);
  const pitch = size / side;
  const gap = pitch >= LABEL_MIN_PITCH ? 3 : pitch >= 12 ? 2 : 1;
  return { side, pitch, inset: gap / 2, cell: pitch - gap };
}

interface CellPaint {
  color: string;
  alpha: number;
  text: string;
  textAlpha: number;
}

/** Completed cells recede; failed, running and scheduled ones stand out. */
function paintOf(status: string, theme: CanvasThemeColors): CellPaint {
  switch (status) {
    case "completed":
      return { color: theme.success, alpha: 0.45, text: theme.baseContent, textAlpha: 0.75 };
    case "failed":
      return { color: theme.error, alpha: 1, text: theme.errorContent, textAlpha: 1 };
    case "running":
      return { color: theme.info, alpha: 0.9, text: theme.infoContent, textAlpha: 1 };
    case "scheduled":
      return { color: theme.warning, alpha: 0.9, text: theme.warningContent, textAlpha: 1 };
    case "cancelled":
      return { color: theme.baseContent, alpha: 0.3, text: theme.baseContent, textAlpha: 0.6 };
    case "skipped":
      return { color: theme.baseContent, alpha: 0.2, text: theme.baseContent, textAlpha: 0.6 };
    default:
      return { color: theme.baseContent, alpha: 0.12, text: theme.baseContent, textAlpha: 0.6 };
  }
}

/** The border around a cell's thumbnail carries the status the plot hides. */
function thumbnailBorderOf(
  status: string,
  theme: CanvasThemeColors,
): { color: string; width: number } {
  switch (status) {
    case "completed":
      return { color: theme.success, width: 1.5 };
    case "failed":
      return { color: theme.error, width: 2 };
    case "running":
      return { color: theme.info, width: 1.5 };
    default:
      return { color: theme.base300, width: 1.5 };
  }
}

/** Names a figure's subscription; the scope is part of it, as a new scope drops the old ones. */
function subscriptionKey(scopeKey: string, { taskId, version }: FigureRequest): string {
  return `${scopeKey}\u0000${taskId}\u0000${version}`;
}

/**
 * The thumbnail of each visible cell, by slot, once a cell is wide enough on screen at `zoom` to
 * show one.
 */
function thumbnailRequests(
  cells: readonly (MatrixCell | undefined)[],
  visibleIndices: readonly number[],
  geometry: MatrixGeometry,
  zoom: number,
): readonly (FigureRequest | null)[] | null {
  if (visibleIndices.length === 0 || geometry.cell * zoom < THUMBNAIL_MIN_SCREEN_CELL) {
    return null;
  }
  return visibleIndices.map((index) => {
    const entry = cells[index];
    return entry && hasStarted(entry) ? cellFigureRequest(entry, "thumbnail") : null;
  });
}

/** Where a canvas is drawn on screen, in CSS pixels of the browser window. */
interface ScreenRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

interface ScreenSize {
  width: number;
  height: number;
}

/** A rect with no layout yet, as happy-dom reports; it counts as fully on screen. */
const UNMEASURED_RECT: ScreenRect = { left: 0, top: 0, width: 0, height: 0 };

function windowSize(): ScreenSize {
  return { width: window.innerWidth, height: window.innerHeight };
}

/** Whether any of a canvas at `rect` is inside the window, with `VIEWPORT_MARGIN` around it. */
function isOnScreen(rect: ScreenRect, viewport: ScreenSize): boolean {
  if (rect.width <= 0 || rect.height <= 0) return true;
  return (
    rect.left + rect.width >= -VIEWPORT_MARGIN &&
    rect.top + rect.height >= -VIEWPORT_MARGIN &&
    rect.left <= viewport.width + VIEWPORT_MARGIN &&
    rect.top <= viewport.height + VIEWPORT_MARGIN
  );
}

/**
 * The slots of a `side` by `side` grid of `count` cells, drawn as a canvas at `rect`, that are
 * inside a window of `viewport` size or within `VIEWPORT_MARGIN` of it. A card wholly outside
 * has none, so panning away from it releases its thumbnails. Without layout (`rect` has no size,
 * as in unit tests) every slot counts, up to `maxSlots`.
 */
export function inViewportSlots(
  rect: ScreenRect,
  side: number,
  count: number,
  viewport: ScreenSize,
  maxSlots = MAX_SUBSCRIBED_SLOTS_PER_CARD,
): number[] {
  if (rect.width <= 0 || rect.height <= 0) {
    return Array.from({ length: Math.min(count, maxSlots) }, (_, slot) => slot);
  }
  const pitchX = rect.width / side;
  const pitchY = rect.height / side;
  // The first line whose far edge reaches the margin, and the last whose near edge is inside it.
  const first = (origin: number, pitch: number) =>
    Math.max(0, Math.ceil((-VIEWPORT_MARGIN - origin) / pitch) - 1);
  const last = (origin: number, pitch: number, extent: number) =>
    Math.min(side - 1, Math.floor((extent + VIEWPORT_MARGIN - origin) / pitch));
  const colStart = first(rect.left, pitchX);
  const colEnd = last(rect.left, pitchX, viewport.width);
  const rowStart = first(rect.top, pitchY);
  const rowEnd = last(rect.top, pitchY, viewport.height);
  const slots: number[] = [];
  for (let row = rowStart; row <= rowEnd; row++) {
    for (let col = colStart; col <= colEnd; col++) {
      const slot = row * side + col;
      if (slot < count) slots.push(slot);
    }
  }
  return slots;
}

interface ExecutionMatrixCanvasProps {
  /** Every target of the execution, in the order the cells follow. */
  qids: readonly string[];
  /** This node's task on each target, by index in `qids`. */
  cells: readonly (MatrixCell | undefined)[];
  /** Which targets the filter keeps; null keeps them all. */
  visibility: readonly boolean[] | null;
  /** The target under the pointer on any card. */
  hoveredQid: string | null;
  /** The target selected on the page, ringed on every card. */
  selectedQid: string | null;
  /** The task open in the preview sidebar. */
  selectedTaskId: string | null;
  /** The figure cache scope the cells' thumbnails are read from; null draws no thumbnails. */
  figureScopeKey: string | null;
  label: string;
  /** Side of the square the matrix is drawn in, in CSS pixels; a card's size by default. */
  size?: number;
  /**
   * How many thumbnails may load at once. A card keeps the default; the expanded matrix raises
   * it so a whole 256 qubit grid shows its figures in one glance.
   */
  maxSubscribedSlots?: number;
  onHover: (hit: MatrixCellHit | null) => void;
  onSelect: (cell: MatrixCell) => void;
}

/**
 * One node's tasks as a square of cells, one per target of the execution. Every card of a graph
 * gives the same target the same cell, so a qubit can be followed from one step to the next and a
 * hovered or selected qubit is outlined on every card at once. A click on a cell opens its task;
 * the click never reaches the node, whose own click lists every task. Once a filter or the flow's
 * zoom makes the cells wide enough on screen, each cell in the browser window shows its task's
 * first figure from the cache the hover preview reads too.
 */
export function ExecutionMatrixCanvas({
  qids,
  cells,
  visibility,
  hoveredQid,
  selectedQid,
  selectedTaskId,
  figureScopeKey,
  label,
  size = MATRIX_CANVAS_SIZE,
  maxSubscribedSlots = MAX_SUBSCRIBED_SLOTS_PER_CARD,
  onHover,
  onSelect,
}: ExecutionMatrixCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const lastHitId = useRef<string | null>(null);
  const [isOverCell, setIsOverCell] = useState(false);
  const theme = useCanvasThemeColors();
  // Bumped when a thumbnail arrives in the cache or finishes decoding, so the card draws again.
  const [figureRevision, redraw] = useReducer((revision: number) => revision + 1, 0);

  // Re-pack visible qubits into a dense ceil(sqrt(M)) grid so 0-15 renders as 4x4 with QID
  // labels and mux0 as 2x2, while every card shares the exact same visible index order.
  const visibleIndices = useMemo(() => {
    if (!visibility) return qids.map((_, i) => i);
    const indices: number[] = [];
    for (let i = 0; i < qids.length; i++) {
      if (visibility[i]) indices.push(i);
    }
    return indices;
  }, [qids, visibility]);

  // The flow's zoom decides whether the cells are wide enough for thumbnails, and with the pan
  // which of them are on screen; the card only follows it once a gesture has settled.
  const transform = useSettledTransform();
  const zoom = transform[2];

  const thumbnails = useMemo(
    () =>
      figureScopeKey === null
        ? null
        : thumbnailRequests(
            cells,
            visibleIndices,
            matrixGeometry(visibleIndices.length, size),
            zoom,
          ),
    [figureScopeKey, cells, visibleIndices, zoom, size],
  );

  // Only the cells inside the browser window are asked for, so a 64 qubit card zoomed in loads
  // the few dozen in view and a card panned off screen releases its thumbnails. They stay loaded
  // while in view; a wider filter or a zoom out drops them at once. Each poll rebuilds the cells,
  // so the subscriptions are kept by figure rather than renewed, which would abort every request
  // still in flight.
  const subscriptionsRef = useRef(new Map<string, () => void>());
  useEffect(() => {
    const subscriptions = subscriptionsRef.current;
    const wanted = new Map<string, FigureRequest>();
    if (figureScopeKey !== null && thumbnails) {
      const rect = canvasRef.current?.getBoundingClientRect() ?? UNMEASURED_RECT;
      const { side } = matrixGeometry(thumbnails.length, size);
      const slots = inViewportSlots(
        rect,
        side,
        thumbnails.length,
        windowSize(),
        maxSubscribedSlots,
      );
      for (const slot of slots) {
        if (wanted.size >= maxSubscribedSlots) break;
        const request = thumbnails[slot];
        if (request) wanted.set(subscriptionKey(figureScopeKey, request), request);
      }
    }
    for (const [key, unsubscribe] of subscriptions) {
      if (wanted.has(key)) continue;
      unsubscribe();
      subscriptions.delete(key);
    }
    if (figureScopeKey === null) return;
    for (const [key, request] of wanted) {
      if (subscriptions.has(key)) continue;
      subscriptions.set(key, figurePreviewCache.subscribe(figureScopeKey, request, redraw));
    }
    // A settled pan moves the card on screen without changing `thumbnails`, so it re-culls here.
  }, [figureScopeKey, thumbnails, transform, size, maxSubscribedSlots]);
  useEffect(() => {
    const subscriptions = subscriptionsRef.current;
    return () => {
      for (const unsubscribe of subscriptions.values()) unsubscribe();
      subscriptions.clear();
    };
  }, []);

  useEffect(() => {
    // Zoomed in, a card on screen is drawn at up to `MAX_BACKING_RATIO` so its thumbnails and
    // labels stay sharp; the cards out of view keep the cheaper device ratio.
    let ratio = devicePixelRatio();
    if (zoom > 1) {
      const rect = canvasRef.current?.getBoundingClientRect() ?? UNMEASURED_RECT;
      if (isOnScreen(rect, windowSize())) ratio = Math.min(ratio * zoom, MAX_BACKING_RATIO);
    }
    const ctx = prepareHiDpiCanvas(canvasRef.current, size, size, ratio);
    if (!ctx) return;

    if (visibleIndices.length === 0) {
      ctx.globalAlpha = 0.45;
      ctx.fillStyle = theme.baseContent;
      ctx.font = `400 11px ${monoFontFamily}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("No match", size / 2, size / 2);
      ctx.globalAlpha = 1;
      return;
    }

    const { side, pitch, inset, cell } = matrixGeometry(visibleIndices.length, size);
    const radius = pitch >= 24 ? 4 : pitch >= 12 ? 2 : 0;
    const showLabels = pitch >= LABEL_MIN_PITCH;
    const labelFont = `500 ${Math.min(12, Math.max(8.5, pitch * 0.24))}px ${monoFontFamily}`;
    if (showLabels) {
      ctx.font = labelFont;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
    }
    const cornerOf = (slot: number) => ({
      x: (slot % side) * pitch + inset,
      y: Math.floor(slot / side) * pitch + inset,
    });
    const fillCell = (x: number, y: number, size: number, color: string, alpha: number) => {
      ctx.globalAlpha = alpha;
      ctx.fillStyle = color;
      traceRoundedRect(ctx, x, y, size, size, radius);
      ctx.fill();
    };
    const ringCell = (slot: number, color: string, width = RING_WIDTH) => {
      const { x, y } = cornerOf(slot);
      ctx.globalAlpha = 1;
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      traceRoundedRect(ctx, x - 1, y - 1, cell + 2, cell + 2, radius + 1);
      ctx.stroke();
    };
    /** The decoded thumbnail of the cell in `slot`, or null to draw its plain status square. */
    const thumbnailOf = (slot: number): HTMLImageElement | null => {
      const request = thumbnails?.[slot];
      if (!request || figureScopeKey === null) return null;
      const snapshot = figurePreviewCache.getSnapshot(figureScopeKey, request);
      if (snapshot.status !== "ready") return null;
      const image = decodedFigureImage(snapshot.url, redraw);
      return isDrawableImage(image) ? image : null;
    };
    /**
     * The figure on a plain card, fitted whole and inset, under a status border and the qubit's
     * name in a small pill; the plot beneath would swallow a bare label.
     */
    const drawThumbnail = (
      x: number,
      y: number,
      image: HTMLImageElement,
      status: string,
      qid: string,
    ) => {
      // Scale chrome inversely with flow zoom so borders and QID pills stay crisp at ~1.5px / 9px
      // on screen instead of covering zoomed-in 64Q/100Q plots.
      const invZoom = 1 / Math.max(zoom, 1);
      const thumbInset = THUMBNAIL_INSET * invZoom;
      fillCell(x, y, cell, theme.base100, 1);
      const box = Math.max(1, cell - thumbInset * 2);
      const scale = Math.min(box / image.naturalWidth, box / image.naturalHeight);
      const width = image.naturalWidth * scale;
      const height = image.naturalHeight * scale;
      ctx.save();
      traceRoundedRect(ctx, x, y, cell, cell, radius);
      ctx.clip();
      ctx.drawImage(image, x + (cell - width) / 2, y + (cell - height) / 2, width, height);
      ctx.restore();

      const border = thumbnailBorderOf(status, theme);
      const borderWidth = border.width * invZoom;
      ctx.strokeStyle = border.color;
      ctx.lineWidth = borderWidth;
      const half = borderWidth / 2;
      traceRoundedRect(ctx, x + half, y + half, cell - borderWidth, cell - borderWidth, radius);
      ctx.stroke();

      const fontSize = Math.min(THUMBNAIL_LABEL_PX, THUMBNAIL_LABEL_PX * invZoom);
      ctx.font = `600 ${fontSize}px ${monoFontFamily}`;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      const text = formatTargetLabel(qid);
      const padX = 3 * invZoom;
      const pillHeight = fontSize * 1.35;
      const pillWidth = Math.min(ctx.measureText(text).width + padX * 2, cell - thumbInset * 2);
      const pillX = x + thumbInset + invZoom;
      const pillY = y + thumbInset + invZoom;
      traceRoundedRect(ctx, pillX, pillY, pillWidth, pillHeight, 3 * invZoom);
      ctx.globalAlpha = 0.85;
      ctx.fillStyle = theme.base100;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.fillStyle = theme.baseContent;
      ctx.fillText(text, pillX + padX, pillY + pillHeight / 2, pillWidth - padX * 2);
      // Back to the plain cells' label style.
      ctx.font = labelFont;
      ctx.textAlign = "center";
    };

    const failedSlots: number[] = [];
    let selectedSlot = -1;
    const selectedQidSlot = resolveSelectedSlot(visibleIndices, qids, selectedQid);
    let hoveredSlot = -1;

    for (let slot = 0; slot < visibleIndices.length; slot++) {
      const origIndex = visibleIndices[slot];
      const qid = qids[origIndex];
      const entry = cells[origIndex];
      if (selectedTaskId !== null && entry?.taskId === selectedTaskId) selectedSlot = slot;
      if (hoveredQid !== null && qid === hoveredQid) hoveredSlot = slot;

      const { x, y } = cornerOf(slot);
      if (entry?.status === "failed") {
        failedSlots.push(slot);
        continue;
      }
      const thumbnail = thumbnailOf(slot);
      if (thumbnail && entry) {
        drawThumbnail(x, y, thumbnail, entry.status, qid);
        continue;
      }
      const paint = paintOf(entry?.status ?? "pending", theme);
      fillCell(x, y, cell, paint.color, paint.alpha);
      if (showLabels && entry) {
        ctx.globalAlpha = paint.textAlpha;
        ctx.fillStyle = paint.text;
        ctx.fillText(formatTargetLabel(qid), x + cell / 2, y + cell / 2, cell - 4);
      }
    }
    // Failed cells are drawn last and a little larger, over the edges of their neighbours.
    for (const slot of failedSlots) {
      const origIndex = visibleIndices[slot];
      const { x, y } = cornerOf(slot);
      const thumbnail = thumbnailOf(slot);
      if (thumbnail) {
        drawThumbnail(x, y, thumbnail, "failed", qids[origIndex]);
        continue;
      }
      const paint = paintOf("failed", theme);
      fillCell(x - 1, y - 1, cell + 2, paint.color, paint.alpha);
      if (showLabels) {
        ctx.globalAlpha = paint.textAlpha;
        ctx.fillStyle = paint.text;
        ctx.fillText(formatTargetLabel(qids[origIndex]), x + cell / 2, y + cell / 2, cell - 4);
      }
    }
    // The page's target keeps a crisp ring on every card; the hovered one is ringed over it.
    if (selectedSlot >= 0 && selectedSlot !== selectedQidSlot) {
      ringCell(selectedSlot, theme.baseContent);
    }
    if (selectedQidSlot >= 0) ringCell(selectedQidSlot, theme.primary, RING_WIDTH + 1);
    if (hoveredSlot >= 0 && hoveredSlot !== selectedQidSlot) ringCell(hoveredSlot, theme.primary);
    ctx.globalAlpha = 1;
    // `figureRevision` redraws the card when a thumbnail arrives or finishes decoding.
  }, [
    qids,
    cells,
    visibleIndices,
    hoveredQid,
    selectedQid,
    selectedTaskId,
    theme,
    thumbnails,
    figureScopeKey,
    figureRevision,
    zoom,
    size,
  ]);

  const hitAt = (event: MouseEvent<HTMLCanvasElement>): MatrixCellHit | null => {
    if (visibleIndices.length === 0) return null;
    const canvas = event.currentTarget;
    const rect = canvas.getBoundingClientRect();
    // Zoomed by React Flow, the canvas is drawn smaller or larger than its CSS size.
    const scale = rect.width > 0 ? rect.width / size : 1;
    const { side, pitch, inset } = matrixGeometry(visibleIndices.length, size);
    const column = Math.floor((event.clientX - rect.left) / scale / pitch);
    const row = Math.floor((event.clientY - rect.top) / scale / pitch);
    if (column < 0 || column >= side || row < 0) return null;
    const slot = row * side + column;
    if (slot >= visibleIndices.length) return null;
    const cell = cells[visibleIndices[slot]];
    if (!cell) return null;
    return {
      cell,
      anchor: {
        x: rect.left + (column * pitch + pitch / 2) * scale,
        top: rect.top + (row * pitch + inset) * scale,
        bottom: rect.top + ((row + 1) * pitch - inset) * scale,
      },
    };
  };

  const handleMouseMove = (event: MouseEvent<HTMLCanvasElement>) => {
    const hit = hitAt(event);
    const hitId = hit?.cell.taskId ?? null;
    if (hitId === lastHitId.current) return;
    lastHitId.current = hitId;
    setIsOverCell(hit !== null);
    onHover(hit);
  };

  const handleMouseLeave = () => {
    if (lastHitId.current === null) return;
    lastHitId.current = null;
    setIsOverCell(false);
    onHover(null);
  };

  const handleClick = (event: MouseEvent<HTMLCanvasElement>) => {
    // The node's own click would list every task; a cell opens its one task instead.
    event.stopPropagation();
    const hit = hitAt(event);
    if (hit) onSelect(hit.cell);
  };

  return (
    <canvas
      ref={canvasRef}
      role="img"
      aria-label={label}
      className={`block ${isOverCell ? "cursor-pointer" : ""}`}
      style={{ width: size, height: size }}
      onMouseMove={handleMouseMove}
      onMouseLeave={handleMouseLeave}
      onClick={handleClick}
    />
  );
}
