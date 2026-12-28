import {
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";

import { gridFullscreenPanelClass } from "@/components/ui/GridFullscreenButton";
import { useFullscreenPanel } from "@/hooks/useFullscreenPanel";

import {
  centerOnWorldPoint,
  clampScale,
  firstItem,
  fitCellBoundsToViewport,
  focusCellInViewport,
  getCanvasLod,
  getVisibleCellBounds,
  hitTestItems,
  isArrowKey,
  pinchZoomPan,
  screenToWorld,
  stepToNextItem,
  type CanvasLod,
  type CellBounds,
  type ChipCanvasItem,
  type ViewTransform,
  type ViewportSize,
} from "./chipCanvasMath";
import { prepareHiDpiCanvas, strokeItemRing } from "./chipCanvasDraw";
import { ChipCanvasMinimap } from "./ChipCanvasMinimap";
import { ChipCanvasToolbar } from "./ChipCanvasToolbar";
import {
  CELL_WORLD_SIZE,
  FIT_PADDING_PX,
  GAP_WORLD_SIZE,
  useChipCanvasCamera,
} from "./useChipCanvasCamera";
import { useCanvasThemeColors, type CanvasThemeColors } from "./useCanvasThemeColors";

/** Everything a caller needs to draw one frame of the visible cells. */
export interface ChipCanvasFrame {
  ctx: CanvasRenderingContext2D;
  transform: ViewTransform;
  viewport: ViewportSize;
  /** Cells on screen, or null when none are. Draw only these. */
  visible: CellBounds | null;
  lod: CanvasLod;
  /** Cell width on screen in CSS pixels. */
  cellPx: number;
  colors: CanvasThemeColors;
  /** Screen position of a cell's top-left corner; fractional cells are allowed. */
  cellOrigin: (row: number, col: number) => { x: number; y: number };
}

/** Where a search jump lands: one item, or a block of cells with an optional selection. */
export type ChipCanvasJumpTarget =
  | { kind: "item"; id: string }
  | { kind: "region"; bounds: CellBounds; select: string | null };

interface ChipCanvasViewportProps {
  rows: number;
  cols: number;
  /** Accessible name of the focusable canvas. */
  ariaLabel: string;
  /** Draws the frame; the viewport clears it first and draws hover and selection rings after. */
  draw: (frame: ChipCanvasFrame) => void;
  /** What can be hovered, selected, and stepped through with the arrow keys. */
  items: readonly ChipCanvasItem[];
  selectedId: string | null;
  onSelectedIdChange: (id: string | null) => void;
  /**
   * A click (`pointer`), or Enter or Space on the selected item (`keyboard`). Return true to
   * consume a click, for example to toggle a download selection, instead of selecting the item.
   */
  onItemActivate?: (id: string, source: "pointer" | "keyboard") => boolean;
  /** Minimap fill of a grid cell, or null for an empty position. */
  getMinimapCellFill?: (row: number, col: number, colors: CanvasThemeColors) => string | null;
  /** Minimap fill of an item drawn over the cells, such as a coupling badge. */
  getMinimapItemFill?: (id: string, colors: CanvasThemeColors) => string | null;
  /** Hover tooltip content of an item. */
  renderTooltip?: (id: string) => ReactNode;
  /** Text announced to screen readers when the selection changes. */
  describeItem?: (id: string) => string;
  /** Resolve a search query to a jump target, or null when nothing matches. */
  onSearch?: (query: string) => ChipCanvasJumpTarget | null;
  searchPlaceholder?: string;
  searchLabel?: string;
  /** Feature controls in the toolbar, such as a direction toggle or download selection. */
  toolbarExtra?: ReactNode;
  /** Alerts above the toolbar, kept in fullscreen. */
  banner?: ReactNode;
  /** Panel docked beside the canvas (below it on narrow screens), kept in fullscreen. */
  aside?: ReactNode;
  /** Offer the fullscreen button; off where the viewport already sits in a dialog. */
  allowFullscreen?: boolean;
}

/** Cell size a double click or search jump zooms to, so the detail level shows. */
const READABLE_CELL_PX = 96;
const ZOOM_STEP = 1.25;
const DRAG_THRESHOLD_PX = 4;

interface PointerPress {
  x: number;
  y: number;
  moved: boolean;
}

interface HoverState {
  id: string;
  x: number;
  y: number;
  /** The camera the hit test ran under; any other camera puts another item under the pointer. */
  transform: ViewTransform;
}

/**
 * Pan/zoom Canvas 2D viewport for a chip, for chips too large for a DOM grid. It draws a grid of
 * cells through the caller's `draw` and makes `items` (qubit cells or coupling badges)
 * selectable.
 *
 * Drag pans, the wheel or a pinch zooms around the pointer, and a double click zooms into an
 * item. With the canvas focused, arrow keys step the selection between items and pan to keep
 * it on screen, Enter or Space activates it, `0` fits the grid, `+` and `-` zoom, and Escape
 * clears the selection. A minimap pans the view, and one shared tooltip follows the pointer.
 */
export function ChipCanvasViewport({
  rows,
  cols,
  ariaLabel,
  draw,
  items,
  selectedId,
  onSelectedIdChange,
  onItemActivate,
  getMinimapCellFill,
  getMinimapItemFill,
  renderTooltip,
  describeItem,
  onSearch,
  searchPlaceholder,
  searchLabel,
  toolbarExtra,
  banner,
  aside,
  allowFullscreen = true,
}: ChipCanvasViewportProps) {
  const wrapperRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pointersRef = useRef(new Map<number, { x: number; y: number }>());
  const pressRef = useRef<PointerPress | null>(null);
  const instructionsId = useId();
  const colors = useCanvasThemeColors();
  const { isFullscreen, toggleFullscreen } = useFullscreenPanel();
  const camera = useChipCanvasCamera(wrapperRef, rows, cols, isFullscreen);
  const { viewport, transform, minScale, maxScale, updateTransform, setTransform, fit, zoomBy } =
    camera;
  const [hoverState, setHover] = useState<HoverState | null>(null);

  const itemsById = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const selectedItem = selectedId !== null ? (itemsById.get(selectedId) ?? null) : null;
  // A keyboard zoom, pan, or search jump moves the item away from a resting pointer; drop the
  // hover until the pointer moves again rather than ringing or describing the old item.
  const hover = hoverState?.transform === transform ? hoverState : null;
  const hoveredItem = hover ? (itemsById.get(hover.id) ?? null) : null;

  const cellPx = CELL_WORLD_SIZE * transform.scale;
  const pitchPx = (CELL_WORLD_SIZE + GAP_WORLD_SIZE) * transform.scale;

  useLayoutEffect(() => {
    const ctx = prepareHiDpiCanvas(canvasRef.current, viewport.width, viewport.height);
    if (!ctx) return;
    const cellOrigin = (row: number, col: number) => ({
      x: transform.offsetX + col * pitchPx,
      y: transform.offsetY + row * pitchPx,
    });
    draw({
      ctx,
      transform,
      viewport,
      visible: getVisibleCellBounds(
        transform,
        viewport,
        rows,
        cols,
        CELL_WORLD_SIZE,
        GAP_WORLD_SIZE,
      ),
      lod: getCanvasLod(cellPx),
      cellPx,
      colors,
      cellOrigin,
    });

    if (hoveredItem && hoveredItem !== selectedItem) {
      ctx.globalAlpha = 0.7;
      strokeItemRing(ctx, hoveredItem, transform, colors.baseContent, 1.5);
      ctx.globalAlpha = 1;
    }
    if (selectedItem) {
      strokeItemRing(
        ctx,
        selectedItem,
        transform,
        colors.primary,
        Math.max(2, Math.min(4, cellPx * 0.06)),
      );
    }
  }, [draw, transform, viewport, rows, cols, cellPx, pitchPx, colors, hoveredItem, selectedItem]);

  const localPoint = (event: { clientX: number; clientY: number }) => {
    const bounds = wrapperRef.current?.getBoundingClientRect();
    return { x: event.clientX - (bounds?.left ?? 0), y: event.clientY - (bounds?.top ?? 0) };
  };

  const itemAt = (x: number, y: number): ChipCanvasItem | null => {
    const world = screenToWorld(transform, x, y);
    return hitTestItems(items, world.x, world.y, CELL_WORLD_SIZE, GAP_WORLD_SIZE);
  };

  const activate = (id: string) => {
    if (onItemActivate?.(id, "pointer")) return;
    onSelectedIdChange(id);
  };

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 && event.pointerType === "mouse") return;
    const point = localPoint(event);
    pointersRef.current.set(event.pointerId, point);
    pressRef.current = pointersRef.current.size === 1 ? { ...point, moved: false } : null;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setHover(null);
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const point = localPoint(event);
    const pointers = pointersRef.current;
    const previous = pointers.get(event.pointerId);
    if (!previous) {
      const item = itemAt(point.x, point.y);
      setHover((prev) =>
        item ? { id: item.id, x: point.x, y: point.y, transform } : prev === null ? prev : null,
      );
      return;
    }

    if (pointers.size >= 2) {
      const [a, b] = [...pointers.entries()].map(([id, p]) => (id === event.pointerId ? point : p));
      const [pa, pb] = [...pointers.values()];
      const before = Math.hypot(pa.x - pb.x, pa.y - pb.y);
      const after = Math.hypot(a.x - b.x, a.y - b.y);
      const prevMid = { x: (pa.x + pb.x) / 2, y: (pa.y + pb.y) / 2 };
      const nextMid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      pointers.set(event.pointerId, point);
      if (before > 0) {
        updateTransform((current) =>
          pinchZoomPan(current, prevMid, nextMid, after / before, minScale, maxScale),
        );
      }
      return;
    }

    pointers.set(event.pointerId, point);
    const press = pressRef.current;
    if (press && !press.moved) {
      if (Math.hypot(point.x - press.x, point.y - press.y) < DRAG_THRESHOLD_PX) return;
      press.moved = true;
    }
    const dx = point.x - previous.x;
    const dy = point.y - previous.y;
    updateTransform((current) => ({
      ...current,
      offsetX: current.offsetX + dx,
      offsetY: current.offsetY + dy,
    }));
  };

  const handlePointerEnd = (event: PointerEvent<HTMLDivElement>, isClick: boolean) => {
    const press = pressRef.current;
    pointersRef.current.delete(event.pointerId);
    pressRef.current = null;
    if (!isClick || !press || press.moved) return;
    const point = localPoint(event);
    const item = itemAt(point.x, point.y);
    if (item) activate(item.id);
    else onSelectedIdChange(null);
  };

  const handleDoubleClick = (event: { clientX: number; clientY: number }) => {
    const point = localPoint(event);
    const item = itemAt(point.x, point.y);
    if (!item) return;
    const pitch = CELL_WORLD_SIZE + GAP_WORLD_SIZE;
    const scale = clampScale(
      Math.max(transform.scale * 2, READABLE_CELL_PX / CELL_WORLD_SIZE),
      minScale,
      maxScale,
    );
    setTransform(
      centerOnWorldPoint(
        viewport,
        item.col * pitch + CELL_WORLD_SIZE / 2,
        item.row * pitch + CELL_WORLD_SIZE / 2,
        scale,
      ),
    );
  };

  const focusItem = (item: ChipCanvasItem, readable: boolean) =>
    updateTransform((current) =>
      focusCellInViewport(item.row, item.col, current, viewport, CELL_WORLD_SIZE, GAP_WORLD_SIZE, {
        minCellScreenPx: readable ? READABLE_CELL_PX : 0,
        maxScale,
        center: readable,
      }),
    );

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget || event.altKey || event.metaKey || event.ctrlKey)
      return;
    const { key } = event;
    if (isArrowKey(key)) {
      event.preventDefault();
      const next = selectedItem ? stepToNextItem(items, selectedItem, key) : firstItem(items);
      if (!next) return;
      onSelectedIdChange(next.id);
      focusItem(next, false);
    } else if ((key === "Enter" || key === " ") && selectedItem) {
      event.preventDefault();
      onItemActivate?.(selectedItem.id, "keyboard");
    } else if (key === "0") {
      event.preventDefault();
      fit();
    } else if (key === "+" || key === "=") {
      event.preventDefault();
      zoomBy(ZOOM_STEP);
    } else if (key === "-" || key === "_") {
      event.preventDefault();
      zoomBy(1 / ZOOM_STEP);
    } else if (key === "Escape" && selectedItem) {
      onSelectedIdChange(null);
    }
  };

  const handleSearch = (query: string): boolean => {
    const target = onSearch?.(query);
    if (!target) return false;
    if (target.kind === "item") {
      const item = itemsById.get(target.id);
      if (!item) return false;
      onSelectedIdChange(item.id);
      focusItem(item, true);
    } else {
      onSelectedIdChange(target.select);
      setTransform(
        fitCellBoundsToViewport(
          target.bounds,
          viewport,
          CELL_WORLD_SIZE,
          GAP_WORLD_SIZE,
          FIT_PADDING_PX * 2,
          Math.min(maxScale, (READABLE_CELL_PX * 1.5) / CELL_WORLD_SIZE),
        ),
      );
    }
    wrapperRef.current?.focus();
    return true;
  };

  const toggleFullscreenAndRefit = () => {
    fit();
    toggleFullscreen();
  };

  const tooltip = hover && renderTooltip ? renderTooltip(hover.id) : null;
  const flipTooltip = hover !== null && hover.x > viewport.width * 0.6;

  return (
    // Positioned in both modes (`fixed` in fullscreen) so the absolutely positioned sr-only
    // text below stays inside it instead of sizing <html> past the app shell.
    <div
      className={
        isFullscreen ? gridFullscreenPanelClass : "relative flex w-full flex-col gap-2 mt-4"
      }
    >
      {banner}
      <ChipCanvasToolbar
        zoomPercent={Math.round(transform.scale * 100)}
        onZoomIn={() => zoomBy(ZOOM_STEP)}
        onZoomOut={() => zoomBy(1 / ZOOM_STEP)}
        onFit={fit}
        isFullscreen={isFullscreen}
        onToggleFullscreen={allowFullscreen ? toggleFullscreenAndRefit : undefined}
        onSearch={onSearch ? handleSearch : undefined}
        searchPlaceholder={searchPlaceholder}
        searchLabel={searchLabel}
        extra={toolbarExtra}
      />
      <div className="flex min-h-0 flex-1 flex-col gap-3 lg:flex-row">
        <div
          ref={wrapperRef}
          role="application"
          aria-roledescription="chip canvas"
          aria-label={ariaLabel}
          aria-describedby={instructionsId}
          tabIndex={0}
          className={`relative min-w-0 flex-1 cursor-grab touch-none overflow-hidden rounded-box border border-base-300 bg-base-200/50 select-none active:cursor-grabbing focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
            isFullscreen ? "min-h-0" : "min-h-[360px]"
          }`}
          style={isFullscreen ? undefined : { height: "min(70vh, 720px)" }}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={(event) => handlePointerEnd(event, true)}
          onPointerCancel={(event) => handlePointerEnd(event, false)}
          onPointerLeave={() => setHover(null)}
          onDoubleClick={handleDoubleClick}
          onKeyDown={handleKeyDown}
        >
          <canvas
            ref={canvasRef}
            aria-hidden="true"
            data-testid="chip-canvas"
            className="absolute inset-0 block h-full w-full"
          />
          <ChipCanvasMinimap
            rows={rows}
            cols={cols}
            cellWorldSize={CELL_WORLD_SIZE}
            gapWorldSize={GAP_WORLD_SIZE}
            transform={transform}
            viewport={viewport}
            colors={colors}
            getCellFill={getMinimapCellFill}
            items={items}
            getItemFill={getMinimapItemFill}
            onPan={setTransform}
          />
          {tooltip && hover && (
            <div
              aria-hidden="true"
              className="pointer-events-none absolute z-30 max-w-64 rounded-field bg-neutral px-2 py-1 text-xs text-neutral-content shadow-md tabular-nums"
              style={{
                left: hover.x + (flipTooltip ? -12 : 12),
                top: hover.y + 12,
                transform: flipTooltip ? "translateX(-100%)" : undefined,
              }}
            >
              {tooltip}
            </div>
          )}
        </div>
        {aside && (
          // The fullscreen panel does not scroll, and neither does a touch on the canvas, so when
          // stacked the aside scrolls itself and leaves the canvas at least half the height.
          <div
            className={`w-full shrink-0 lg:w-80 ${
              isFullscreen ? "max-lg:max-h-1/2 max-lg:overflow-y-auto" : ""
            }`}
          >
            {aside}
          </div>
        )}
      </div>
      <p id={instructionsId} className="sr-only top-0 left-0">
        Arrow keys move the selection, Enter activates it, plus and minus zoom, 0 fits the chip,
        Escape clears the selection.
      </p>
      <div aria-live="polite" className="sr-only top-0 left-0">
        {selectedItem && describeItem ? describeItem(selectedItem.id) : ""}
      </div>
    </div>
  );
}
