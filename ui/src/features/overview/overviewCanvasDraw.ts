import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import {
  canvasFont,
  drawMuxLabels,
  drawMuxOutlines,
  drawQubitBackdrop,
  traceRoundedRect,
} from "@/components/canvas/chipCanvasDraw";

import {
  SUMMARY_BAR_HALF_ALONG,
  type OverviewCanvasMarkers,
  type OverviewCouplingModel,
  type OverviewQubitModel,
} from "./overviewCanvasModel";

// Text over a color-scale fill is white with a soft shadow, as on the DOM grid's cells.
const ON_FILL_TEXT = "#ffffff";
const ON_FILL_SHADOW = "rgba(0, 0, 0, 0.45)";
/** Below this cell size text is unreadable; the heatmap shows colors and markers only. */
const MIN_TEXT_CELL_PX = 22;
/** From this cell size up, MUX labels fit without covering the values. */
const MIN_MUX_LABEL_CELL_PX = 56;

interface ScreenBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

/**
 * Note marker at the top-right corner of a box and forum marker at the bottom-right, the
 * canvas form of the DOM grids' StickyNote and MessageSquare badges.
 */
function drawMarkers(
  frame: ChipCanvasFrame,
  box: ScreenBox,
  markers: OverviewCanvasMarkers,
  outside: boolean,
): void {
  const { ctx, cellPx, colors } = frame;
  if (markers.note === null && !markers.hasForumDiscussion) return;
  const radius = Math.max(2.5, Math.min(7, cellPx * 0.09));
  const inset = outside ? -radius * 0.3 : radius + Math.max(1, cellPx * 0.04);
  const cx = box.x + box.width - inset;
  ctx.lineWidth = Math.max(1, radius * 0.3);
  if (markers.note !== null) {
    const cy = box.y + inset;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.fillStyle = markers.note === "note" ? colors.warning : colors.base100;
    ctx.fill();
    ctx.strokeStyle = markers.note === "note" ? colors.warningContent : colors.base300;
    ctx.stroke();
  }
  if (markers.hasForumDiscussion) {
    const cy = box.y + box.height - inset;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.fillStyle = markers.forumColor ?? colors.info;
    ctx.fill();
    ctx.strokeStyle = colors.base100;
    ctx.stroke();
  }
}

function resetText(ctx: CanvasRenderingContext2D): void {
  ctx.globalAlpha = 1;
  ctx.shadowColor = "transparent";
  ctx.shadowBlur = 0;
}

/**
 * Draw every qubit tile of the Overview heatmap: color-scale tiles with QID and value in the
 * metric presentation, or neutral tiles tinted by pinned summaries and forum links in the
 * summary presentation, with note and forum markers and MUX outlines.
 */
export function drawOverviewQubitFrame(frame: ChipCanvasFrame, model: OverviewQubitModel): void {
  const { ctx, visible, cellPx, colors, cellOrigin } = frame;
  if (!visible) return;
  const radius = cellPx * 0.12;
  const showText = cellPx >= MIN_TEXT_CELL_PX;

  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const cell = model.cells[row * model.cols + col];
      const { x, y } = cellOrigin(row, col);
      traceRoundedRect(ctx, x, y, cellPx, cellPx, radius);
      if (!cell) {
        ctx.globalAlpha = model.summary ? 0.25 : 0.3;
        ctx.fillStyle = colors.base300;
        ctx.fill();
        ctx.globalAlpha = 1;
        continue;
      }
      if (model.summary) {
        const accent = cell.hasTargetNote
          ? colors.warning
          : cell.hasForumDiscussion
            ? colors.info
            : null;
        ctx.fillStyle = colors.base100;
        ctx.fill();
        if (accent) {
          ctx.globalAlpha = 0.12;
          ctx.fillStyle = accent;
          ctx.fill();
          ctx.globalAlpha = 1;
        }
        ctx.lineWidth = 1;
        ctx.strokeStyle = accent ?? colors.base300;
        ctx.stroke();
      } else {
        ctx.globalAlpha = cell.fill ? 1 : 0.5;
        ctx.fillStyle = cell.fill ?? colors.base300;
        ctx.fill();
        ctx.globalAlpha = 1;
      }
    }
  }

  if (model.showMux) drawMuxOutlines(frame, model.muxGroups);

  if (showText) {
    ctx.textBaseline = "middle";
    for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
      for (let col = visible.colStart; col <= visible.colEnd; col++) {
        const cell = model.cells[row * model.cols + col];
        if (!cell) continue;
        const { x, y } = cellOrigin(row, col);
        if (model.summary) {
          ctx.fillStyle = colors.baseContent;
          ctx.textAlign = "center";
          ctx.font = canvasFont(cellPx * 0.24);
          ctx.fillText(`Q${cell.qid}`, x + cellPx / 2, y + cellPx / 2);
          continue;
        }
        const hasFill = cell.fill !== null;
        const pad = cellPx * 0.08;
        ctx.shadowColor = hasFill ? ON_FILL_SHADOW : "transparent";
        ctx.shadowBlur = hasFill ? 2 : 0;
        ctx.fillStyle = hasFill ? ON_FILL_TEXT : colors.baseContent;
        ctx.globalAlpha = hasFill ? 0.95 : 0.7;
        ctx.textAlign = "left";
        ctx.font = canvasFont(cellPx * 0.18);
        ctx.fillText(cell.qid, x + pad, y + pad + cellPx * 0.09);
        ctx.textAlign = "center";
        ctx.globalAlpha = cell.value === null ? 0.45 : 1;
        ctx.font = canvasFont(cellPx * 0.22);
        ctx.fillText(
          cell.value === null ? "N/A" : cell.value.toFixed(2),
          x + cellPx / 2,
          y + cellPx * 0.62,
        );
        resetText(ctx);
      }
    }
    resetText(ctx);
  }

  for (let row = visible.rowStart; row <= visible.rowEnd; row++) {
    for (let col = visible.colStart; col <= visible.colEnd; col++) {
      const cell = model.cells[row * model.cols + col];
      if (!cell) continue;
      const { x, y } = cellOrigin(row, col);
      drawMarkers(frame, { x, y, width: cellPx, height: cellPx }, cell, false);
    }
  }

  if (model.showMux && cellPx >= MIN_MUX_LABEL_CELL_PX) drawMuxLabels(frame, model.muxGroups);
}

function drawArrow(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  length: number,
  dirX: number,
  dirY: number,
): void {
  const norm = Math.hypot(dirX, dirY) || 1;
  const ux = dirX / norm;
  const uy = dirY / norm;
  const half = length / 2;
  const head = length * 0.35;
  const tipX = cx + ux * half;
  const tipY = cy + uy * half;
  ctx.beginPath();
  ctx.moveTo(cx - ux * half, cy - uy * half);
  ctx.lineTo(tipX, tipY);
  ctx.moveTo(tipX - ux * head - uy * head * 0.6, tipY - uy * head + ux * head * 0.6);
  ctx.lineTo(tipX, tipY);
  ctx.lineTo(tipX - ux * head + uy * head * 0.6, tipY - uy * head - ux * head * 0.6);
  ctx.stroke();
}

/**
 * Draw the Overview coupling heatmap: faint qubit tiles, then a badge per coupling with its
 * value and direction arrow (metric) or a thin bar along the coupling tinted by pinned
 * summaries and forum links (summary), each with note and forum markers.
 */
export function drawOverviewCouplingFrame(
  frame: ChipCanvasFrame,
  model: OverviewCouplingModel,
): void {
  const { ctx, cellPx, colors, cellOrigin, viewport } = frame;
  drawQubitBackdrop(frame, model.qidAt, model.cols);
  if (model.showMux) drawMuxOutlines(frame, model.muxGroups);
  const showText = cellPx >= MIN_TEXT_CELL_PX;

  model.items.forEach((item, index) => {
    const coupling = model.couplings[index];
    const origin = cellOrigin(item.row, item.col);
    const cx = origin.x + cellPx / 2;
    const cy = origin.y + cellPx / 2;
    const width = item.halfWidth * 2 * cellPx;
    const height = item.halfHeight * 2 * cellPx;
    const box = { x: cx - width / 2, y: cy - height / 2, width, height };
    if (box.x + width < 0 || box.y + height < 0) return;
    if (box.x > viewport.width || box.y > viewport.height) return;

    if (model.summary) {
      // A bar along the coupling, rotated for diagonal (e.g. heavy-hex) couplings.
      const thickness = Math.max(4, cellPx * 0.12);
      const length = SUMMARY_BAR_HALF_ALONG * 2 * cellPx;
      const angle = Math.atan2(coupling.dirY, coupling.dirX);
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(angle);
      traceRoundedRect(ctx, -length / 2, -thickness / 2, length, thickness, thickness / 2);
      ctx.restore();
      const accent = coupling.hasTargetNote
        ? colors.warning
        : coupling.hasForumDiscussion
          ? colors.info
          : null;
      ctx.globalAlpha = accent ? 0.95 : 0.3;
      ctx.fillStyle = accent ?? colors.baseContent;
      ctx.fill();
      ctx.globalAlpha = 1;
      const cos = Math.abs(Math.cos(angle));
      const sin = Math.abs(Math.sin(angle));
      const barWidth = length * cos + thickness * sin;
      const barHeight = length * sin + thickness * cos;
      drawMarkers(
        frame,
        { x: cx - barWidth / 2, y: cy - barHeight / 2, width: barWidth, height: barHeight },
        coupling,
        true,
      );
      return;
    }

    traceRoundedRect(ctx, box.x, box.y, width, height, height * 0.25);
    ctx.globalAlpha = coupling.fill ? 1 : 0.6;
    ctx.fillStyle = coupling.fill ?? colors.base300;
    ctx.fill();
    ctx.globalAlpha = 1;

    if (showText) {
      const hasFill = coupling.fill !== null;
      ctx.shadowColor = hasFill ? ON_FILL_SHADOW : "transparent";
      ctx.shadowBlur = hasFill ? 2 : 0;
      ctx.fillStyle = hasFill ? ON_FILL_TEXT : colors.baseContent;
      ctx.strokeStyle = hasFill ? ON_FILL_TEXT : colors.baseContent;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.globalAlpha = coupling.value === null ? 0.5 : 1;
      ctx.font = canvasFont(height * 0.36);
      ctx.fillText(
        coupling.value === null ? "—" : coupling.value.toFixed(2),
        cx,
        cy - height * 0.12,
      );
      ctx.lineWidth = Math.max(1, cellPx * 0.025);
      drawArrow(ctx, cx, cy + height * 0.26, width * 0.3, coupling.dirX, coupling.dirY);
      resetText(ctx);
    }
    drawMarkers(frame, box, coupling, true);
  });

  if (model.showMux && cellPx >= MIN_MUX_LABEL_CELL_PX) drawMuxLabels(frame, model.muxGroups);
}
