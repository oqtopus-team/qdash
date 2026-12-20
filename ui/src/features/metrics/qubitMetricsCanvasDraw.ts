import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import {
  canvasFont,
  drawMuxLabels,
  drawMuxOutlines,
  traceRoundedRect,
} from "@/components/canvas/chipCanvasDraw";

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

  if (model.showMux) drawMuxOutlines(frame, model.muxGroups);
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

  if (lod === "detail" && model.showMux) drawMuxLabels(frame, model.muxGroups);
}
