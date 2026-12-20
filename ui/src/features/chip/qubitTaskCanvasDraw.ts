import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import {
  canvasFont,
  drawMuxLabels,
  drawMuxOutlines,
  traceRoundedRect,
} from "@/components/canvas/chipCanvasDraw";
import type { ChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import type { Task } from "@/schemas";

import { drawDownloadSelection, drawStatusGlyph, taskStatusColors } from "./taskCanvasDraw";

export interface QubitTaskDrawState {
  layout: ChipCanvasLayout;
  /** Task of the qubit in a cell, by the cell's qid. */
  taskOf: (qid: string) => Task | null;
  isDownloadMode: boolean;
  isSelectedForDownload: (qid: string) => boolean;
  canBeDownloaded: (qid: string) => boolean;
}

/**
 * Draw status-colored qubit tiles: plain tiles in `overview`, plus QID and a status glyph in
 * `compact`, plus the status word and MUX labels in `detail`. In download mode, qubits without
 * artifacts are dimmed and selected ones carry a primary ring and check mark.
 */
export function drawQubitTaskFrame(frame: ChipCanvasFrame, state: QubitTaskDrawState): void {
  const { ctx, visible, lod, cellPx, colors, cellOrigin } = frame;
  const { layout } = state;
  if (!visible) return;
  const radius = cellPx * 0.14;

  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const qid = layout.qidAt[row * layout.cols + col];
      const { x, y } = cellOrigin(row, col);
      traceRoundedRect(ctx, x, y, cellPx, cellPx, radius);
      const task = qid !== undefined ? state.taskOf(qid) : null;
      if (!task) {
        ctx.globalAlpha = qid === undefined ? 0.35 : 0.8;
        ctx.fillStyle = colors.base300;
        ctx.fill();
        ctx.globalAlpha = 1;
        if (qid !== undefined && lod !== "overview") {
          ctx.fillStyle = colors.baseContent;
          ctx.globalAlpha = 0.5;
          ctx.font = canvasFont(cellPx * 0.2);
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(qid, x + cellPx / 2, y + cellPx / 2);
          ctx.globalAlpha = 1;
        }
        continue;
      }

      const unavailable = qid !== undefined && state.isDownloadMode && !state.canBeDownloaded(qid);
      const status = taskStatusColors(task.status, colors);
      ctx.globalAlpha = unavailable ? 0.35 : 1;
      ctx.fillStyle = status.fill;
      ctx.fill();

      if (lod !== "overview" && qid !== undefined) {
        const pad = cellPx * 0.08;
        ctx.fillStyle = status.content;
        ctx.font = canvasFont(cellPx * 0.17);
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(qid, x + pad, y + pad);
        drawStatusGlyph(
          ctx,
          task.status,
          x + cellPx - pad,
          y + cellPx - pad * 0.5,
          cellPx * 0.22,
          status.content,
        );
        if (lod === "detail" && task.status) {
          ctx.fillStyle = status.content;
          ctx.globalAlpha = unavailable ? 0.3 : 0.85;
          ctx.font = canvasFont(cellPx * 0.12);
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(task.status, x + cellPx / 2, y + cellPx / 2);
        }
      }
      ctx.globalAlpha = 1;

      if (qid !== undefined && state.isDownloadMode && state.isSelectedForDownload(qid)) {
        drawDownloadSelection(ctx, x, y, cellPx, cellPx, colors);
      }
    }
  }

  if (layout.showMux) drawMuxOutlines(frame, layout.muxGroups);
  if (lod === "detail" && layout.showMux) drawMuxLabels(frame, layout.muxGroups);
}
