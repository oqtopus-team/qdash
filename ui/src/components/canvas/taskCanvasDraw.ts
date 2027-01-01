import { canvasFont, drawCheckBadge, traceRoundedRect } from "./chipCanvasDraw";
import type { CanvasThemeColors } from "./useCanvasThemeColors";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

import { type CellFigure, cellFigure } from "./cellFigure";

type TaskStatusKind = "completed" | "failed" | "running" | "waiting";

function statusKind(status: string | undefined): TaskStatusKind {
  if (status === "completed" || status === "failed" || status === "running") return status;
  return "waiting";
}

/**
 * Fill and text colors of a task status, with the meaning of `taskTileStatusFill`: success
 * for completed, error for failed, and warning for running and waiting (told apart by glyph).
 */
export function taskStatusColors(
  status: string | undefined,
  colors: CanvasThemeColors,
): { fill: string; content: string } {
  switch (statusKind(status)) {
    case "completed":
      return { fill: colors.success, content: colors.successContent };
    case "failed":
      return { fill: colors.error, content: colors.errorContent };
    default:
      return { fill: colors.warning, content: colors.warningContent };
  }
}

// Completed tiles stay unmarked so a healthy chip reads quietly, as on the DOM grid.
const STATUS_GLYPHS: Record<TaskStatusKind, string | null> = {
  completed: null,
  failed: "✕",
  running: "↻",
  waiting: "…",
};

/** Non-color status cue drawn at a tile's bottom-right corner. */
export function drawStatusGlyph(
  ctx: CanvasRenderingContext2D,
  status: string | undefined,
  right: number,
  bottom: number,
  sizePx: number,
  color: string,
): void {
  const glyph = STATUS_GLYPHS[statusKind(status)];
  if (!glyph) return;
  ctx.fillStyle = color;
  ctx.font = canvasFont(sizePx, 700);
  ctx.textAlign = "right";
  ctx.textBaseline = "bottom";
  ctx.fillText(glyph, right, bottom);
}

/** The download selection of a task canvas, keyed by the canvas's item IDs. */
export interface TaskDownloadSelection {
  isSelected: (id: string) => boolean;
  /** Whether the item has artifacts to download; one without is dimmed. */
  isAvailable: (id: string) => boolean;
}

/** Primary tint, ring, and check mark over an item selected for download. */
export function drawDownloadSelection(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  colors: CanvasThemeColors,
): void {
  const radius = Math.min(width, height) * 0.2;
  traceRoundedRect(ctx, x, y, width, height, radius);
  ctx.globalAlpha = 0.25;
  ctx.fillStyle = colors.primary;
  ctx.fill();
  ctx.globalAlpha = 1;
  ctx.strokeStyle = colors.primary;
  ctx.lineWidth = Math.max(1.5, Math.min(3, width * 0.05));
  ctx.stroke();
  drawCheckBadge(
    ctx,
    x + width / 2,
    y + height / 2,
    Math.max(3, Math.min(width, height) * 0.2),
    colors.primary,
    colors.primaryContent,
  );
}

/**
 * Smallest on-screen card side, in CSS pixels, at which a figure is fetched and drawn. A
 * 144-qubit chip's coupling cards (about 20px tall in an 800x560 view) clear it; a fully
 * zoomed-out large chip does not, so it never loads every figure at once.
 */
const FIGURE_MIN_PX = 16;

/** Where a draw gets task figures: a figure cache, started once per drawn frame. */
export interface TaskFigureSource {
  /** Called once at the start of every drawn frame, before any `getImage`. */
  beginFrame: () => void;
  /** Called once at the end of every drawn frame, even one that drew no cell. */
  endFrame: () => void;
  /**
   * Loaded image of a cell's figure for a card of `width` x `height` device pixels, or null
   * while it loads or after it failed.
   */
  getImage: (figure: CellFigure, width: number, height: number) => HTMLImageElement | null;
  /**
   * What to draw for a loaded image shown at `width` x `height` device pixels: a downscaled
   * copy close to that size, or the image itself when it needs none.
   */
  getScaledSource: (image: HTMLImageElement, width: number, height: number) => CanvasImageSource;
  /**
   * Maximum number of figures the cache can hold in a single frame. When more visible cells
   * have figures than this limit, callers skip figure drawing for the whole frame so the view
   * renders a uniform status heatmap instead of partially populated figures.
   */
  readonly maxEntries?: number;
}

/** Device pixels per unit of the context's coordinates; 1 when the context cannot tell. */
function deviceScale(ctx: CanvasRenderingContext2D): number {
  return ctx.getTransform?.()?.a || 1;
}

/**
 * Loaded figure to draw for a task on a card of `width` x `height` CSS pixels, or null to draw
 * the status tile. Cards too small to read neither fetch nor draw figures.
 */
export function loadedTaskFigure(
  ctx: CanvasRenderingContext2D,
  task: ChipTaskRow | null,
  width: number,
  height: number,
  figures: TaskFigureSource | undefined,
): HTMLImageElement | null {
  if (!task || !figures || Math.min(width, height) < FIGURE_MIN_PX) return null;
  const figure = cellFigure(task);
  if (figure === null) return null;
  const dpr = deviceScale(ctx);
  return figures.getImage(figure, width * dpr, height * dpr);
}

// Figures are plots on white, so the card stays white in every theme, like the DOM grid.
const FIGURE_CARD_FILL = "#ffffff";

interface FigureCardRect {
  x: number;
  y: number;
  width: number;
  height: number;
  radius: number;
}

/**
 * Draw a loaded figure fitted inside a white rounded card (`object-contain`), with a thin
 * inset so the figure fills nearly the whole card. The figure sits on whole device pixels, so
 * it is not blurred across pixel boundaries. The caller's `globalAlpha` applies.
 */
export function drawFigureCard(
  ctx: CanvasRenderingContext2D,
  image: HTMLImageElement,
  rect: FigureCardRect,
  colors: CanvasThemeColors,
  figures?: Pick<TaskFigureSource, "getScaledSource">,
): void {
  const { x, y, width, height, radius } = rect;
  traceRoundedRect(ctx, x, y, width, height, radius);
  ctx.fillStyle = FIGURE_CARD_FILL;
  ctx.fill();

  const inset = Math.min(width, height) * 0.02;
  const boxWidth = width - inset * 2;
  const boxHeight = height - inset * 2;
  const scale = Math.min(boxWidth / image.naturalWidth, boxHeight / image.naturalHeight);
  const dpr = deviceScale(ctx);
  // Size and position snap separately, so a figure keeps its size while the view pans.
  const pixelWidth = Math.max(1, Math.round(image.naturalWidth * scale * dpr));
  const pixelHeight = Math.max(1, Math.round(image.naturalHeight * scale * dpr));
  const drawWidth = pixelWidth / dpr;
  const drawHeight = pixelHeight / dpr;
  const drawX = Math.round((x + (width - drawWidth) / 2) * dpr) / dpr;
  const drawY = Math.round((y + (height - drawHeight) / 2) * dpr) / dpr;
  const source = figures?.getScaledSource(image, pixelWidth, pixelHeight) ?? image;
  ctx.save();
  ctx.clip();
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(source, drawX, drawY, drawWidth, drawHeight);
  ctx.restore();

  traceRoundedRect(ctx, x, y, width, height, radius);
  ctx.strokeStyle = colors.base300;
  ctx.lineWidth = 1;
  ctx.stroke();
}

/**
 * Small translucent label pill at a figure card's top corner: its left edge is at `x`, or its
 * right edge when `align` is `right`.
 */
export function drawFigureLabel(
  ctx: CanvasRenderingContext2D,
  text: string,
  x: number,
  top: number,
  fontPx: number,
  colors: CanvasThemeColors,
  align: "left" | "right" = "left",
): void {
  const alpha = ctx.globalAlpha;
  const padX = fontPx * 0.35;
  const padY = fontPx * 0.2;
  ctx.font = canvasFont(fontPx);
  const width = ctx.measureText(text).width + padX * 2;
  const height = fontPx + padY * 2;
  const left = align === "right" ? x - width : x;
  traceRoundedRect(ctx, left, top, width, height, height * 0.3);
  ctx.globalAlpha = alpha * 0.75;
  ctx.fillStyle = colors.base100;
  ctx.fill();
  ctx.globalAlpha = alpha;
  ctx.fillStyle = colors.baseContent;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillText(text, left + padX, top + height / 2);
}

/**
 * Status marker at a figure card's bottom-right corner: a status-colored disc holding the
 * status glyph, or a small dot for completed results, as on the DOM grid.
 */
export function drawFigureStatusMark(
  ctx: CanvasRenderingContext2D,
  status: string | undefined,
  right: number,
  bottom: number,
  sizePx: number,
  colors: CanvasThemeColors,
): void {
  const { fill, content } = taskStatusColors(status, colors);
  const glyph = STATUS_GLYPHS[statusKind(status)];
  const radius = glyph ? sizePx / 2 : sizePx * 0.28;
  const cx = right - radius;
  const cy = bottom - radius;
  ctx.fillStyle = fill;
  ctx.beginPath();
  ctx.arc(cx, cy, radius, 0, Math.PI * 2);
  ctx.fill();
  if (!glyph) return;
  ctx.fillStyle = content;
  ctx.font = canvasFont(sizePx * 0.7, 700);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(glyph, cx, cy);
}
