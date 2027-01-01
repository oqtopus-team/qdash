import { cellFigure } from "./cellFigure";
import type { CanvasCoupling } from "./chipCanvasCouplings";
import type { ChipCanvasFrame } from "./ChipCanvasViewport";
import {
  canvasFont,
  drawMuxLabels,
  drawMuxOutlines,
  drawQubitBackdrop,
  traceRoundedRect,
} from "./chipCanvasDraw";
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

/**
 * Half size of a coupling card as a fraction of a cell: landscape, like most result plots.
 * A coupling sits half a pitch (0.55 cell) from its perpendicular neighbors on both axes, so
 * a card under 0.55 cell tall never overlaps them; its width only has to clear the next
 * parallel coupling a whole pitch away. The width also leaves the qubit IDs at cell centers
 * uncovered.
 */
export const COUPLING_TASK_HALF_WIDTH = 0.36;
export const COUPLING_TASK_HALF_HEIGHT = 0.26;

/** Smallest card height, in CSS pixels, whose ID pill is still legible over the figure. */
const FIGURE_LABEL_MIN_PX = 40;

interface CouplingTaskDrawState {
  layout: ChipCanvasLayout;
  couplings: readonly CanvasCoupling[];
  taskOf: (couplingId: string) => ChipTaskRow | null;
  /** Text of a coupling's ID pill; its direction, such as `0→1`, by default. */
  labelOf?: (coupling: CanvasCoupling) => string;
  /** How many tasks a coupling's card stands for, shown when more than one; 1 by default. */
  countOf?: (couplingId: string) => number;
  /** Set only while the user picks couplings to download. */
  download?: TaskDownloadSelection | null;
  /** Source of the couplings' result figures; without one, every coupling is a badge. */
  figures?: TaskFigureSource;
}

/**
 * Draw subtle qubit cells, MUX outlines, and a card per coupling: its result figure with an
 * ID pill and a status mark once the card is large enough to read one, and otherwise (or
 * until the figure has loaded) a status-colored badge, plain in `overview`, plus a status
 * glyph in `compact`, plus the coupling ID in `detail`. A coupling with several tasks also shows
 * their count at its top-right corner. MUX labels join in `detail`. In
 * download mode, couplings without artifacts are dimmed and selected ones carry a primary
 * ring and check mark.
 */
export function drawCouplingTaskFrame(frame: ChipCanvasFrame, state: CouplingTaskDrawState): void {
  state.figures?.beginFrame();
  drawCouplings(frame, state);
  state.figures?.endFrame();
}

function drawCouplings(frame: ChipCanvasFrame, state: CouplingTaskDrawState): void {
  const { ctx, lod, cellPx, colors, cellOrigin, viewport } = frame;
  const { layout, download } = state;
  drawQubitBackdrop(frame, layout.qidAt, layout.cols);
  if (layout.showMux) drawMuxOutlines(frame, layout.muxGroups);

  const width = cellPx * COUPLING_TASK_HALF_WIDTH * 2;
  const height = cellPx * COUPLING_TASK_HALF_HEIGHT * 2;
  const radius = height * 0.18;
  let activeFigures = state.figures;
  if (activeFigures?.maxEntries) {
    let count = 0;
    for (const coupling of state.couplings) {
      const origin = cellOrigin(coupling.row, coupling.col);
      const x = origin.x + cellPx / 2 - width / 2;
      const y = origin.y + cellPx / 2 - height / 2;
      if (x + width < 0 || y + height < 0 || x > viewport.width || y > viewport.height) continue;
      const task = state.taskOf(coupling.id);
      if (task && cellFigure(task) !== null) {
        count += 1;
        if (count > activeFigures.maxEntries) {
          activeFigures = undefined;
          break;
        }
      }
    }
  }
  for (const coupling of state.couplings) {
    const origin = cellOrigin(coupling.row, coupling.col);
    const x = origin.x + cellPx / 2 - width / 2;
    const y = origin.y + cellPx / 2 - height / 2;
    if (x + width < 0 || y + height < 0 || x > viewport.width || y > viewport.height) continue;
    const task = state.taskOf(coupling.id);
    const status = taskStatusColors(task?.status, colors);
    const unavailable = !!download && !download.isAvailable(coupling.id);
    const label = state.labelOf?.(coupling) ?? `${coupling.source}→${coupling.target}`;
    const count = state.countOf?.(coupling.id) ?? 1;
    ctx.globalAlpha = unavailable ? 0.35 : 1;

    const figure = loadedTaskFigure(ctx, task, width, height, activeFigures);
    if (figure) {
      // Overlays stop growing past readable sizes so a zoomed-in figure stays unobstructed.
      const inset = Math.min(height * 0.05, 4);
      drawFigureCard(ctx, figure, { x, y, width, height, radius }, colors, state.figures);
      if (height >= FIGURE_LABEL_MIN_PX) {
        const fontPx = Math.min(height * 0.16, 12);
        drawFigureLabel(ctx, label, x + inset, y + inset, fontPx, colors);
        if (count > 1) {
          const right = x + width - inset;
          drawFigureLabel(ctx, String(count), right, y + inset, fontPx, colors, "right");
        }
      }
      drawFigureStatusMark(
        ctx,
        task?.status,
        x + width - inset,
        y + height - inset,
        Math.min(height * 0.2, 14),
        colors,
      );
    } else {
      traceRoundedRect(ctx, x, y, width, height, radius);
      ctx.fillStyle = status.fill;
      ctx.fill();
      if (lod !== "overview") {
        drawStatusGlyph(
          ctx,
          task?.status,
          x + width - height * 0.1,
          y + height,
          height * 0.4,
          status.content,
        );
        if (count > 1) {
          ctx.fillStyle = status.content;
          ctx.font = canvasFont(height * 0.2, 700);
          ctx.textAlign = "right";
          ctx.textBaseline = "top";
          ctx.fillText(String(count), x + width - height * 0.1, y + height * 0.1);
        }
      }
      if (lod === "detail") {
        ctx.fillStyle = status.content;
        ctx.font = canvasFont(height * 0.2);
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(label, x + width / 2, y + height * 0.4);
      }
    }
    ctx.globalAlpha = 1;
    if (download?.isSelected(coupling.id)) {
      drawDownloadSelection(ctx, x, y, width, height, colors);
    }
  }

  if (lod === "detail" && layout.showMux) drawMuxLabels(frame, layout.muxGroups);
}
