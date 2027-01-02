import type { MuxGroupBox } from "@/lib/utils/mux-groups";

import { itemWorldRect, type ChipCanvasItem, type ViewTransform } from "./chipCanvasMath";
import type { ChipCanvasFrame } from "./ChipCanvasViewport";
import { CELL_WORLD_SIZE, GAP_WORLD_SIZE } from "./useChipCanvasCamera";

/** The device pixel ratio, or 1 without a window. */
export function devicePixelRatio(): number {
  return typeof window === "undefined" ? 1 : window.devicePixelRatio || 1;
}

/**
 * Size a canvas's backing store to `width` x `height` CSS pixels at `ratio` backing pixels per
 * CSS pixel (the device pixel ratio by default) and return a context that draws in CSS pixels,
 * or null when the canvas has no 2D context.
 */
export function prepareHiDpiCanvas(
  canvas: HTMLCanvasElement | null,
  width: number,
  height: number,
  ratio: number = devicePixelRatio(),
): CanvasRenderingContext2D | null {
  if (!canvas) return null;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const backingWidth = Math.max(1, Math.round(width * ratio));
  const backingHeight = Math.max(1, Math.round(height * ratio));
  if (canvas.width !== backingWidth) canvas.width = backingWidth;
  if (canvas.height !== backingHeight) canvas.height = backingHeight;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  // Resizing the backing store resets these, so set them for every frame.
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.clearRect(0, 0, width, height);
  return ctx;
}

/** Trace a rounded rectangle path; the caller fills or strokes it. */
export function traceRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  radius: number,
): void {
  const r = Math.max(0, Math.min(radius, width / 2, height / 2));
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + width - r, y);
  ctx.arcTo(x + width, y, x + width, y + r, r);
  ctx.lineTo(x + width, y + height - r);
  ctx.arcTo(x + width, y + height, x + width - r, y + height, r);
  ctx.lineTo(x + r, y + height);
  ctx.arcTo(x, y + height, x, y + height - r, r);
  ctx.lineTo(x, y + r);
  ctx.arcTo(x, y, x + r, y, r);
  ctx.closePath();
}

/** Font shorthand in the app's sans-serif stack. */
export function canvasFont(sizePx: number, weight = 500): string {
  return `${weight} ${Math.max(1, Math.round(sizePx * 10) / 10)}px ui-sans-serif, system-ui, sans-serif`;
}

function muxScreenRect(frame: ChipCanvasFrame, box: MuxGroupBox) {
  const topLeft = frame.cellOrigin(box.minRow, box.minCol);
  const bottomRight = frame.cellOrigin(box.maxRow, box.maxCol);
  return {
    x: topLeft.x,
    y: topLeft.y,
    width: bottomRight.x + frame.cellPx - topLeft.x,
    height: bottomRight.y + frame.cellPx - topLeft.y,
  };
}

function isOnScreen(
  frame: ChipCanvasFrame,
  rect: { x: number; y: number; width: number; height: number },
): boolean {
  return (
    rect.x + rect.width >= 0 &&
    rect.y + rect.height >= 0 &&
    rect.x <= frame.viewport.width &&
    rect.y <= frame.viewport.height
  );
}

/** Outline each on-screen MUX, alternating primary and secondary like the DOM grids. */
export function drawMuxOutlines(frame: ChipCanvasFrame, muxGroups: readonly MuxGroupBox[]): void {
  const { ctx, cellPx, colors } = frame;
  const outset = Math.max(1, cellPx * 0.05);
  ctx.lineWidth = Math.max(1, Math.min(2, cellPx * 0.04));
  ctx.globalAlpha = 0.45;
  for (const box of muxGroups) {
    const rect = muxScreenRect(frame, box);
    if (!isOnScreen(frame, rect)) continue;
    ctx.strokeStyle = box.isEven ? colors.primary : colors.secondary;
    traceRoundedRect(
      ctx,
      rect.x - outset,
      rect.y - outset,
      rect.width + outset * 2,
      rect.height + outset * 2,
      cellPx * 0.18,
    );
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

/**
 * Label each on-screen MUX in a pill at its center; a single-cell MUX labels its bottom-left
 * corner so the cell's own text stays readable.
 */
export function drawMuxLabels(frame: ChipCanvasFrame, muxGroups: readonly MuxGroupBox[]): void {
  const { ctx, cellPx, colors } = frame;
  const fontPx = Math.max(9, cellPx * 0.12);
  ctx.font = canvasFont(fontPx);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const box of muxGroups) {
    const rect = muxScreenRect(frame, box);
    if (!isOnScreen(frame, rect)) continue;
    const label = `MUX${box.muxId}`;
    const singleCell = box.cells.length === 1;
    const width = ctx.measureText(label).width + fontPx;
    const height = fontPx * 1.5;
    const cx = singleCell ? rect.x + width / 2 + 2 : rect.x + rect.width / 2;
    const cy = singleCell ? rect.y + rect.height - height / 2 - 2 : rect.y + rect.height / 2;
    ctx.globalAlpha = 0.85;
    ctx.fillStyle = colors.base100;
    traceRoundedRect(ctx, cx - width / 2, cy - height / 2, width, height, height / 3);
    ctx.fill();
    ctx.globalAlpha = 0.7;
    ctx.fillStyle = colors.baseContent;
    ctx.fillText(label, cx, cy);
  }
  ctx.globalAlpha = 1;
}

/**
 * Subtle qubit cells behind coupling badges, with each QID once cells are large enough to
 * read (the compact level and up).
 */
export function drawQubitBackdrop(
  frame: ChipCanvasFrame,
  qidAt: readonly (string | undefined)[],
  cols: number,
): void {
  const { ctx, visible, cellPx, colors, cellOrigin, lod } = frame;
  if (!visible) return;
  const radius = cellPx * 0.14;
  ctx.fillStyle = colors.base300;
  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const qid = qidAt[row * cols + col];
      ctx.globalAlpha = qid === undefined ? 0.2 : 0.5;
      const { x, y } = cellOrigin(row, col);
      traceRoundedRect(ctx, x, y, cellPx, cellPx, radius);
      ctx.fill();
    }
  }
  ctx.globalAlpha = 1;
  if (lod === "overview") return;
  ctx.fillStyle = colors.baseContent;
  ctx.globalAlpha = 0.4;
  ctx.font = canvasFont(cellPx * 0.2);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const qid = qidAt[row * cols + col];
      if (qid === undefined) continue;
      const { x, y } = cellOrigin(row, col);
      ctx.fillText(qid, x + cellPx / 2, y + cellPx / 2);
    }
  }
  ctx.globalAlpha = 1;
}

/** A filled circle with a check mark, for items selected for download. */
export function drawCheckBadge(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  radius: number,
  fill: string,
  stroke: string,
): void {
  ctx.fillStyle = fill;
  ctx.beginPath();
  ctx.arc(cx, cy, radius, 0, Math.PI * 2);
  ctx.fill();
  ctx.strokeStyle = stroke;
  ctx.lineWidth = Math.max(1.5, radius * 0.3);
  ctx.beginPath();
  ctx.moveTo(cx - radius * 0.45, cy);
  ctx.lineTo(cx - radius * 0.1, cy + radius * 0.35);
  ctx.lineTo(cx + radius * 0.5, cy - radius * 0.35);
  ctx.stroke();
}

/** Stroke a hover or selection ring just outside an item's box. */
export function strokeItemRing(
  ctx: CanvasRenderingContext2D,
  item: ChipCanvasItem,
  transform: ViewTransform,
  color: string,
  width: number,
): void {
  const rect = itemWorldRect(item, CELL_WORLD_SIZE, GAP_WORLD_SIZE);
  const x = transform.offsetX + rect.x * transform.scale;
  const y = transform.offsetY + rect.y * transform.scale;
  const w = rect.width * transform.scale;
  const h = rect.height * transform.scale;
  const inset = width / 2;
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  traceRoundedRect(ctx, x - inset, y - inset, w + width, h + width, Math.min(w, h) * 0.2 + inset);
  ctx.stroke();
}
