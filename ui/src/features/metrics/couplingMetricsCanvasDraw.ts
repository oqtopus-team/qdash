import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import {
  canvasFont,
  drawMuxLabels,
  drawMuxOutlines,
  drawQubitBackdrop,
  traceRoundedRect,
} from "@/components/canvas/chipCanvasDraw";

import {
  COUPLING_BADGE_HALF_HEIGHT,
  COUPLING_BADGE_HALF_WIDTH,
  type CouplingMetricsModel,
} from "./couplingMetricsCanvasModel";

// Text over a color-scale fill is white with a soft shadow, as on the DOM grid's badges.
const ON_FILL_TEXT = "#ffffff";
const ON_FILL_SHADOW = "rgba(0, 0, 0, 0.45)";

/**
 * Draw subtle qubit cells, MUX outlines, and coupling badges at the frame's semantic zoom
 * level: colored bars in `overview`, the 2-decimal value in `compact`, and the coupling ID
 * with a 4-decimal value and MUX labels in `detail`.
 */
export function drawCouplingMetricsFrame(
  frame: ChipCanvasFrame,
  model: CouplingMetricsModel,
): void {
  const { ctx, lod, cellPx, colors, cellOrigin, viewport } = frame;
  drawQubitBackdrop(frame, model.qidAt, model.cols);
  if (model.showMux) drawMuxOutlines(frame, model.muxGroups);

  const width = cellPx * COUPLING_BADGE_HALF_WIDTH * 2;
  const height = cellPx * COUPLING_BADGE_HALF_HEIGHT * 2;
  for (const coupling of model.couplings) {
    const origin = cellOrigin(coupling.row, coupling.col);
    const cx = origin.x + cellPx / 2;
    const cy = origin.y + cellPx / 2;
    if (cx + width < 0 || cy + height < 0 || cx - width > viewport.width) continue;
    if (cy - height > viewport.height) continue;

    traceRoundedRect(ctx, cx - width / 2, cy - height / 2, width, height, height * 0.25);
    ctx.globalAlpha = coupling.fill ? 1 : 0.7;
    ctx.fillStyle = coupling.fill ?? colors.base300;
    ctx.fill();
    ctx.globalAlpha = 1;
    if (lod === "overview") continue;

    const value = coupling.metric?.value ?? null;
    const hasFill = coupling.fill !== null;
    ctx.shadowColor = hasFill ? ON_FILL_SHADOW : "transparent";
    ctx.shadowBlur = hasFill ? 2 : 0;
    ctx.fillStyle = hasFill ? ON_FILL_TEXT : colors.baseContent;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    if (lod === "detail") {
      ctx.globalAlpha = hasFill ? 0.85 : 0.6;
      ctx.font = canvasFont(height * 0.28);
      ctx.fillText(`${coupling.source}→${coupling.target}`, cx, cy - height * 0.22);
      ctx.globalAlpha = value === null ? 0.5 : 1;
      ctx.font = canvasFont(height * 0.32);
      ctx.fillText(value === null ? "—" : value.toFixed(4), cx, cy + height * 0.18);
    } else {
      ctx.globalAlpha = value === null ? 0.5 : 1;
      ctx.font = canvasFont(height * 0.42);
      ctx.fillText(value === null ? "—" : value.toFixed(2), cx, cy);
    }
    ctx.globalAlpha = 1;
  }
  ctx.shadowColor = "transparent";
  ctx.shadowBlur = 0;

  if (lod === "detail" && model.showMux) drawMuxLabels(frame, model.muxGroups);
}
