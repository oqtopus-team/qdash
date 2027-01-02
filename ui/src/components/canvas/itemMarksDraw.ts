import { canvasFont, traceRoundedRect } from "./chipCanvasDraw";
import type { ChipCanvasItem } from "./chipCanvasMath";
import type { ChipCanvasFrame } from "./ChipCanvasViewport";
import type { CanvasThemeColors } from "./useCanvasThemeColors";

/**
 * What a mark says about an item: `excluded` is hatched with a dashed outline, `awaiting` is an
 * empty outlined tile, and `failed` is an outline around whatever the item already shows.
 */
export type CanvasItemMark = "excluded" | "awaiting" | "failed";

// Shared so a frame of a thousand items allocates none of them.
const DASHED = [4, 3];
const SOLID: number[] = [];
const MIN_LABEL_PX = 6;

/** Diagonal hatching of a box, clipped by arithmetic because a canvas clip per item is slow. */
function strokeHatch(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
): void {
  const spacing = Math.max(5, Math.min(width, height) / 5);
  ctx.beginPath();
  for (let offset = spacing; offset < width + height; offset += spacing) {
    const startX = Math.min(offset, width);
    const endY = Math.min(offset, height);
    ctx.moveTo(x + startX, y + offset - startX);
    ctx.lineTo(x + offset - endY, y + endY);
  }
  ctx.stroke();
}

function markColor(mark: CanvasItemMark, colors: CanvasThemeColors): string {
  if (mark === "failed") return colors.error;
  return mark === "awaiting" ? colors.info : colors.baseContent;
}

/** Fill of a marked item on the minimap, where neither hatching nor an outline is visible. */
export function itemMarkFill(mark: CanvasItemMark, colors: CanvasThemeColors): string {
  return mark === "excluded" ? colors.neutral : markColor(mark, colors);
}

/** Draw the marks of the items on screen, over a frame that already shows their results. */
export function drawItemMarks(
  { ctx, cellPx, cellOrigin, colors, viewport, lod }: ChipCanvasFrame,
  items: readonly ChipCanvasItem[],
  markOf: (id: string) => CanvasItemMark | undefined,
): void {
  for (const item of items) {
    const mark = markOf(item.id);
    if (!mark) continue;
    const width = cellPx * item.halfWidth * 2;
    const height = cellPx * item.halfHeight * 2;
    const origin = cellOrigin(item.row, item.col);
    const x = origin.x + (cellPx - width) / 2;
    const y = origin.y + (cellPx - height) / 2;
    if (x + width < 0 || y + height < 0 || x > viewport.width || y > viewport.height) continue;

    const side = Math.min(width, height);
    const color = markColor(mark, colors);
    traceRoundedRect(ctx, x, y, width, height, side * 0.14);
    if (mark !== "failed") {
      ctx.fillStyle = colors.base200;
      ctx.fill();
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(1, Math.min(3, side * (mark === "failed" ? 0.08 : 0.04)));
    if (mark === "excluded") {
      ctx.globalAlpha = 0.5;
      ctx.setLineDash(DASHED);
      ctx.stroke();
      ctx.setLineDash(SOLID);
      ctx.globalAlpha = 0.2;
      ctx.lineWidth = 1;
      strokeHatch(ctx, x, y, width, height);
      ctx.globalAlpha = 1;
    } else {
      ctx.stroke();
    }

    const fontPx = Math.min(side * 0.24, 14);
    if (mark === "failed" || lod === "overview" || fontPx < MIN_LABEL_PX) continue;
    ctx.globalAlpha = mark === "excluded" ? 0.7 : 1;
    ctx.fillStyle = colors.baseContent;
    ctx.font = canvasFont(fontPx);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(item.id, x + width / 2, y + height / 2);
    ctx.globalAlpha = 1;
  }
}
