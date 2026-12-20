import type { CanvasCoupling } from "@/components/canvas/chipCanvasCouplings";
import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import {
  canvasFont,
  drawMuxLabels,
  drawMuxOutlines,
  drawQubitBackdrop,
  traceRoundedRect,
} from "@/components/canvas/chipCanvasDraw";
import type { ChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import type { Task } from "@/schemas";

import { drawDownloadSelection, drawStatusGlyph, taskStatusColors } from "./taskCanvasDraw";

/** Badge size as a fraction of a cell; a little over the DOM grid's 0.45 dot. */
export const COUPLING_TASK_HALF_SIZE = 0.25;

export interface CouplingTaskDrawState {
  layout: ChipCanvasLayout;
  couplings: readonly CanvasCoupling[];
  taskOf: (couplingId: string) => Task | null;
  isDownloadMode: boolean;
  isSelectedForDownload: (couplingId: string) => boolean;
  canBeDownloaded: (couplingId: string) => boolean;
}

/**
 * Draw subtle qubit cells, MUX outlines, and status-colored coupling badges: plain badges in
 * `overview`, plus a status glyph in `compact`, plus the coupling ID and MUX labels in
 * `detail`. In download mode, couplings without artifacts are dimmed and selected ones carry
 * a primary ring and check mark.
 */
export function drawCouplingTaskFrame(frame: ChipCanvasFrame, state: CouplingTaskDrawState): void {
  const { ctx, lod, cellPx, colors, cellOrigin, viewport } = frame;
  const { layout } = state;
  drawQubitBackdrop(frame, layout.qidAt, layout.cols);
  if (layout.showMux) drawMuxOutlines(frame, layout.muxGroups);

  const size = cellPx * COUPLING_TASK_HALF_SIZE * 2;
  for (const coupling of state.couplings) {
    const origin = cellOrigin(coupling.row, coupling.col);
    const x = origin.x + cellPx / 2 - size / 2;
    const y = origin.y + cellPx / 2 - size / 2;
    if (x + size < 0 || y + size < 0 || x > viewport.width || y > viewport.height) continue;
    const task = state.taskOf(coupling.id);
    const status = taskStatusColors(task?.status, colors);
    const unavailable = state.isDownloadMode && !state.canBeDownloaded(coupling.id);

    traceRoundedRect(ctx, x, y, size, size, size * 0.22);
    ctx.globalAlpha = unavailable ? 0.35 : 1;
    ctx.fillStyle = status.fill;
    ctx.fill();
    if (lod !== "overview") {
      drawStatusGlyph(
        ctx,
        task?.status,
        x + size - size * 0.1,
        y + size,
        size * 0.4,
        status.content,
      );
    }
    if (lod === "detail") {
      ctx.fillStyle = status.content;
      ctx.font = canvasFont(size * 0.2);
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(`${coupling.source}→${coupling.target}`, x + size / 2, y + size * 0.4);
    }
    ctx.globalAlpha = 1;
    if (state.isDownloadMode && state.isSelectedForDownload(coupling.id)) {
      drawDownloadSelection(ctx, x, y, size, size, colors);
    }
  }

  if (lod === "detail" && layout.showMux) drawMuxLabels(frame, layout.muxGroups);
}
