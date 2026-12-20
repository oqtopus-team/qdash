import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import { canvasFont, traceRoundedRect } from "@/components/canvas/chipCanvasDraw";

import type { QubitCanvasModel } from "./qubitMetricsCanvasModel";

// Text over a color-scale fill is white with a soft shadow, as on the DOM grid's cells.
const ON_FILL_TEXT = "#ffffff";
const ON_FILL_SHADOW = "rgba(0, 0, 0, 0.45)";

/**
 * Draw the visible qubit cells at the frame's semantic zoom level: colored tiles in
 * `overview`, plus QID and value in `compact`, plus stddev, unit, and MUX labels in `detail`.
 */
export function drawQubitMetricsFrame(
  frame: ChipCanvasFrame,
  model: QubitCanvasModel,
  unit: string,
): void {
  const { ctx, visible, lod, cellPx, colors, cellOrigin } = frame;
  if (!visible) return;
  const radius = cellPx * 0.14;

  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const cell = model.cells[row * model.cols + col];
      const { x, y } = cellOrigin(row, col);
      traceRoundedRect(ctx, x, y, cellPx, cellPx, radius);
      if (!cell) {
        ctx.globalAlpha = 0.35;
        ctx.fillStyle = colors.base300;
        ctx.fill();
        ctx.globalAlpha = 1;
        continue;
      }
      ctx.fillStyle = cell.fill ?? colors.base300;
      ctx.fill();
    }
  }

  if (model.showMux) drawMuxOutlines(frame, model);
  if (lod === "overview") return;

  ctx.textBaseline = "middle";
  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const cell = model.cells[row * model.cols + col];
      if (!cell) continue;
      const { x, y } = cellOrigin(row, col);
      const value = cell.metric?.value ?? null;
      const hasFill = cell.fill !== null;
      const pad = cellPx * 0.08;

      ctx.shadowColor = hasFill ? ON_FILL_SHADOW : "transparent";
      ctx.shadowBlur = hasFill ? 2 : 0;
      ctx.fillStyle = hasFill ? ON_FILL_TEXT : colors.baseContent;

      ctx.globalAlpha = hasFill ? 0.95 : 0.7;
      ctx.textAlign = "left";
      ctx.font = canvasFont(cellPx * 0.17);
      ctx.fillText(cell.qid, x + pad, y + pad + cellPx * 0.09);

      if (lod === "detail") {
        ctx.globalAlpha = hasFill ? 0.85 : 0.5;
        ctx.textAlign = "right";
        ctx.font = canvasFont(cellPx * 0.13);
        ctx.fillText(`(${unit})`, x + cellPx - pad, y + pad + cellPx * 0.08);
      }

      const showStddev = lod === "detail" && value !== null && cell.metric?.stddev != null;
      const valueY = y + cellPx * (showStddev ? 0.56 : 0.6);
      ctx.textAlign = "center";
      ctx.globalAlpha = value === null ? 0.45 : 1;
      ctx.font = canvasFont(cellPx * 0.23);
      ctx.fillText(value === null ? "N/A" : value.toFixed(2), x + cellPx / 2, valueY);

      if (showStddev) {
        ctx.globalAlpha = 0.85;
        ctx.font = canvasFont(cellPx * 0.13);
        ctx.fillText(`± ${cell.metric?.stddev?.toFixed(2)}`, x + cellPx / 2, valueY + cellPx * 0.2);
      }
    }
  }
  ctx.globalAlpha = 1;
  ctx.shadowColor = "transparent";
  ctx.shadowBlur = 0;

  if (lod === "detail" && model.showMux) drawMuxLabels(frame, model);
}

function muxScreenRect(frame: ChipCanvasFrame, box: QubitCanvasModel["muxGroups"][number]) {
  const topLeft = frame.cellOrigin(box.minRow, box.minCol);
  const bottomRight = frame.cellOrigin(box.maxRow, box.maxCol);
  return {
    x: topLeft.x,
    y: topLeft.y,
    width: bottomRight.x + frame.cellPx - topLeft.x,
    height: bottomRight.y + frame.cellPx - topLeft.y,
  };
}

function isOnScreen(frame: ChipCanvasFrame, rect: ReturnType<typeof muxScreenRect>): boolean {
  return (
    rect.x + rect.width >= 0 &&
    rect.y + rect.height >= 0 &&
    rect.x <= frame.viewport.width &&
    rect.y <= frame.viewport.height
  );
}

function drawMuxOutlines(frame: ChipCanvasFrame, model: QubitCanvasModel): void {
  const { ctx, cellPx, colors } = frame;
  const outset = Math.max(1, cellPx * 0.05);
  ctx.lineWidth = Math.max(1, Math.min(2, cellPx * 0.04));
  ctx.globalAlpha = 0.45;
  for (const box of model.muxGroups) {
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

function drawMuxLabels(frame: ChipCanvasFrame, model: QubitCanvasModel): void {
  const { ctx, cellPx, colors } = frame;
  const fontPx = Math.max(9, cellPx * 0.12);
  ctx.font = canvasFont(fontPx);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const box of model.muxGroups) {
    const rect = muxScreenRect(frame, box);
    if (!isOnScreen(frame, rect)) continue;
    const label = `MUX${box.muxId}`;
    const singleCell = box.cells.length === 1;
    const width = ctx.measureText(label).width + fontPx;
    const height = fontPx * 1.5;
    // A single-cell MUX labels its bottom-left corner so the value stays readable.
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
