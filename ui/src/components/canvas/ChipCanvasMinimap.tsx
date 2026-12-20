import { useEffect, useMemo, useRef, type PointerEvent } from "react";

import {
  computeMinimapLayout,
  gridWorldSize,
  itemWorldRect,
  minimapViewportRect,
  panToMinimapPoint,
  type ChipCanvasItem,
  type ViewTransform,
  type ViewportSize,
} from "./chipCanvasMath";
import type { CanvasThemeColors } from "./useCanvasThemeColors";
import { prepareHiDpiCanvas } from "./chipCanvasDraw";

const MINIMAP_MAX_WIDTH = 176;
const MINIMAP_MAX_HEIGHT = 132;
const MINIMAP_PADDING = 6;

interface ChipCanvasMinimapProps {
  rows: number;
  cols: number;
  cellWorldSize: number;
  gapWorldSize: number;
  transform: ViewTransform;
  viewport: ViewportSize;
  colors: CanvasThemeColors;
  /** Fill of a grid cell, or null for an empty position. Called once per cell per redraw. */
  getCellFill?: (row: number, col: number, colors: CanvasThemeColors) => string | null;
  /** Items drawn over the cells with `getItemFill`, such as coupling badges. */
  items?: readonly ChipCanvasItem[];
  getItemFill?: (id: string, colors: CanvasThemeColors) => string | null;
  onPan: (transform: ViewTransform) => void;
}

/**
 * Overview of the whole grid with the main viewport's rectangle. Pressing or dragging on it
 * pans the main view. It is a pointer shortcut only: the keyboard reaches every cell through
 * the main canvas, so the minimap stays out of the accessibility tree.
 */
export function ChipCanvasMinimap({
  rows,
  cols,
  cellWorldSize,
  gapWorldSize,
  transform,
  viewport,
  colors,
  getCellFill,
  items,
  getItemFill,
  onPan,
}: ChipCanvasMinimapProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const draggingRef = useRef(false);

  const world = useMemo(
    () => gridWorldSize(rows, cols, cellWorldSize, gapWorldSize),
    [rows, cols, cellWorldSize, gapWorldSize],
  );
  const layout = useMemo(
    () =>
      computeMinimapLayout(
        world.width,
        world.height,
        MINIMAP_MAX_WIDTH,
        MINIMAP_MAX_HEIGHT,
        MINIMAP_PADDING,
      ),
    [world],
  );

  // Cells change with the data and theme; the viewport rectangle with every pan.
  useEffect(() => {
    const ctx = prepareHiDpiCanvas(canvasRef.current, layout.width, layout.height);
    if (!ctx) return;
    ctx.fillStyle = colors.base200;
    ctx.fillRect(0, 0, layout.width, layout.height);

    const pitch = (cellWorldSize + gapWorldSize) * layout.scale;
    const cellPx = Math.max(1, cellWorldSize * layout.scale);
    if (getCellFill) {
      for (let row = 0; row < rows; row++) {
        for (let col = 0; col < cols; col++) {
          const fill = getCellFill(row, col, colors);
          if (!fill) continue;
          ctx.fillStyle = fill;
          ctx.fillRect(layout.offsetX + col * pitch, layout.offsetY + row * pitch, cellPx, cellPx);
        }
      }
    }
    if (items && getItemFill) {
      for (const item of items) {
        const fill = getItemFill(item.id, colors);
        if (!fill) continue;
        const rect = itemWorldRect(item, cellWorldSize, gapWorldSize);
        ctx.fillStyle = fill;
        ctx.fillRect(
          layout.offsetX + rect.x * layout.scale,
          layout.offsetY + rect.y * layout.scale,
          Math.max(1, rect.width * layout.scale),
          Math.max(1, rect.height * layout.scale),
        );
      }
    }

    const rect = minimapViewportRect(transform, viewport, layout);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, layout.width, layout.height);
    ctx.clip();
    ctx.globalAlpha = 0.15;
    ctx.fillStyle = colors.primary;
    ctx.fillRect(rect.x, rect.y, rect.width, rect.height);
    ctx.globalAlpha = 1;
    ctx.strokeStyle = colors.primary;
    ctx.lineWidth = 1.5;
    ctx.strokeRect(rect.x, rect.y, rect.width, rect.height);
    ctx.restore();
  }, [
    layout,
    rows,
    cols,
    cellWorldSize,
    gapWorldSize,
    getCellFill,
    items,
    getItemFill,
    transform,
    viewport,
    colors,
  ]);

  const panTo = (event: PointerEvent<HTMLCanvasElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    onPan(
      panToMinimapPoint(
        event.clientX - bounds.left,
        event.clientY - bounds.top,
        layout,
        transform,
        viewport,
      ),
    );
  };

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      data-testid="chip-canvas-minimap"
      className="absolute right-2 bottom-2 z-20 cursor-pointer touch-none rounded-box border border-base-300 shadow-md"
      style={{ width: layout.width, height: layout.height }}
      onPointerDown={(event) => {
        event.stopPropagation();
        draggingRef.current = true;
        event.currentTarget.setPointerCapture?.(event.pointerId);
        panTo(event);
      }}
      onPointerMove={(event) => {
        event.stopPropagation();
        if (draggingRef.current) panTo(event);
      }}
      onPointerUp={(event) => {
        event.stopPropagation();
        draggingRef.current = false;
      }}
      onPointerCancel={() => {
        draggingRef.current = false;
      }}
      onDoubleClick={(event) => event.stopPropagation()}
    />
  );
}
