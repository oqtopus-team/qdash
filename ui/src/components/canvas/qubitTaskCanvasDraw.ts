import { cellFigure } from "./cellFigure";
import type { ChipCanvasFrame } from "./ChipCanvasViewport";
import { canvasFont, drawMuxLabels, drawMuxOutlines, traceRoundedRect } from "./chipCanvasDraw";
import type { ChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

import {
  drawDownloadSelection,
  drawFigureCard,
  drawFigureLabel,
  drawFigureStatusMark,
  drawStatusGlyph,
  loadedTaskFigure,
  taskStatusColors,
  type TaskDownloadSelection,
  type TaskFigureSource,
} from "./taskCanvasDraw";

interface QubitTaskDrawState {
  layout: ChipCanvasLayout;
  /** Task of the qubit in a cell, by the cell's qid. */
  taskOf: (qid: string) => ChipTaskRow | null;
  /** How many tasks a qubit's cell stands for, shown when more than one; 1 by default. */
  countOf?: (qid: string) => number;
  /** Set only while the user picks qubits to download. */
  download?: TaskDownloadSelection | null;
  /** Source of the qubits' result figures; without one, every qubit is a status tile. */
  figures?: TaskFigureSource;
}

/**
 * Draw each qubit's result figure on a white card with a status mark, plus a QID pill from
 * `compact` up, once a cell is large enough to show one. Until the figure has loaded, or when there is none, the
 * qubit is a status-colored tile: plain in `overview`, plus QID and a status glyph in
 * `compact`, plus the status word in `detail`. A qubit with several tasks also shows their count
 * at its top-right corner. MUX labels join in `detail`. In download mode,
 * qubits without artifacts are dimmed and selected ones carry a primary ring and check mark.
 */
export function drawQubitTaskFrame(frame: ChipCanvasFrame, state: QubitTaskDrawState): void {
  state.figures?.beginFrame();
  drawQubits(frame, state);
  state.figures?.endFrame();
}

function fitsQubitFigureBudget(
  visible: NonNullable<ChipCanvasFrame["visible"]>,
  layout: ChipCanvasLayout,
  taskOf: (qid: string) => ChipTaskRow | null,
  figures: TaskFigureSource | undefined,
): boolean {
  if (!figures?.maxEntries) return true;
  let count = 0;
  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const qid = layout.qidAt[row * layout.cols + col];
      if (qid === undefined) continue;
      const task = taskOf(qid);
      if (task && cellFigure(task) !== null) {
        count += 1;
        if (count > figures.maxEntries) return false;
      }
    }
  }
  return true;
}

function drawQubits(frame: ChipCanvasFrame, state: QubitTaskDrawState): void {
  const { ctx, visible, lod, cellPx, colors, cellOrigin } = frame;
  const { layout, download } = state;
  if (!visible) return;
  const radius = cellPx * 0.14;
  const activeFigures = fitsQubitFigureBudget(visible, layout, state.taskOf, state.figures)
    ? state.figures
    : undefined;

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

      const unavailable = qid !== undefined && !!download && !download.isAvailable(qid);
      const count = qid !== undefined ? (state.countOf?.(qid) ?? 1) : 1;
      const status = taskStatusColors(task.status, colors);
      ctx.globalAlpha = unavailable ? 0.35 : 1;
      const figure = loadedTaskFigure(ctx, task, cellPx, cellPx, activeFigures);

      if (figure && qid !== undefined) {
        // Overlays stop growing past readable sizes so a zoomed-in figure stays unobstructed.
        const inset = Math.min(cellPx * 0.04, 4);
        const card = { x, y, width: cellPx, height: cellPx, radius };
        drawFigureCard(ctx, figure, card, colors, state.figures);
        if (lod !== "overview") {
          const fontPx = Math.min(cellPx * 0.15, 12);
          drawFigureLabel(ctx, qid, x + inset, y + inset, fontPx, colors);
          if (count > 1) {
            const right = x + cellPx - inset;
            drawFigureLabel(ctx, String(count), right, y + inset, fontPx, colors, "right");
          }
        }
        drawFigureStatusMark(
          ctx,
          task.status,
          x + cellPx - inset,
          y + cellPx - inset,
          Math.min(cellPx * 0.16, 14),
          colors,
        );
      } else {
        ctx.fillStyle = status.fill;
        ctx.fill();
      }

      if (!figure && lod !== "overview" && qid !== undefined) {
        const pad = cellPx * 0.08;
        ctx.fillStyle = status.content;
        ctx.font = canvasFont(cellPx * 0.17);
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(qid, x + pad, y + pad);
        if (count > 1) {
          ctx.textAlign = "right";
          ctx.fillText(String(count), x + cellPx - pad, y + pad);
        }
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

      if (qid !== undefined && download?.isSelected(qid)) {
        drawDownloadSelection(ctx, x, y, cellPx, cellPx, colors);
      }
    }
  }

  if (layout.showMux) drawMuxOutlines(frame, layout.muxGroups);
  if (lod === "detail" && layout.showMux) drawMuxLabels(frame, layout.muxGroups);
}
