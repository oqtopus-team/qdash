import { canvasFont, drawCheckBadge, traceRoundedRect } from "@/components/canvas/chipCanvasDraw";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";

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
