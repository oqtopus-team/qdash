import {
  useCallback,
  useEffect,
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
  firstPopulatedCell,
  fitCellBoundsToViewport,
  fitGridToViewport,
  focusCellInViewport,
  getCanvasLod,
  getVisibleCellBounds,
  hitTestGridCell,
  isArrowKey,
  pinchZoomPan,
  screenToWorld,
  stepToNextCell,
  zoomAtPoint,
  type CanvasLod,
  type CellBounds,
  type GridCell,
  type ViewTransform,
  type ViewportSize,
} from "./chipCanvasMath";
import { prepareHiDpiCanvas, traceRoundedRect } from "./chipCanvasDraw";
import { ChipCanvasMinimap } from "./ChipCanvasMinimap";
import { ChipCanvasToolbar } from "./ChipCanvasToolbar";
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
  /** Screen position of a cell's top-left corner. */
  cellOrigin: (row: number, col: number) => { x: number; y: number };
}

/** Where a search jump lands: one cell, or a block of cells with an optional selection. */
export type ChipCanvasJumpTarget =
  | { kind: "cell"; cell: GridCell }
  | { kind: "region"; bounds: CellBounds; select: GridCell | null };

interface ChipCanvasViewportProps {
  rows: number;
  cols: number;
  /** Accessible name of the focusable canvas. */
  ariaLabel: string;
  /** Draws the cells; the viewport clears the frame and draws hover and selection rings. */
  draw: (frame: ChipCanvasFrame) => void;
  /** Minimap fill of a cell, or null for an empty position. */
  getMinimapCellFill: (row: number, col: number, colors: CanvasThemeColors) => string | null;
  /** Whether a cell holds something to select; empty positions are skipped by the keyboard. */
  isCellPopulated: (row: number, col: number) => boolean;
  selectedCell: GridCell | null;
  onSelectedCellChange: (cell: GridCell | null) => void;
  /** Hover tooltip content of a populated cell. */
  renderTooltip?: (cell: GridCell) => ReactNode;
  /** Text announced to screen readers when the selection changes. */
  describeCell?: (cell: GridCell) => string;
  /** Resolve a search query to a jump target, or null when nothing matches. */
  onSearch?: (query: string) => ChipCanvasJumpTarget | null;
  searchPlaceholder?: string;
  searchLabel?: string;
  /** Panel docked beside the canvas (below it on narrow screens), kept in fullscreen. */
  aside?: ReactNode;
}

const CELL_WORLD_SIZE = 60;
const GAP_WORLD_SIZE = 6;
const FIT_PADDING_PX = 24;
/** The largest a cell may get on screen. */
const MAX_CELL_PX = 220;
/** Cell size a double click or search jump zooms to, so the detail level shows. */
const READABLE_CELL_PX = 96;
const ZOOM_STEP = 1.25;
const DRAG_THRESHOLD_PX = 4;
// happy-dom and a not-yet-laid-out container report no size; draw at a sensible default.
const FALLBACK_VIEWPORT: ViewportSize = { width: 800, height: 560 };

interface PointerPress {
  x: number;
  y: number;
  moved: boolean;
}

interface HoverState {
  cell: GridCell;
  x: number;
  y: number;
}

const sameCell = (a: GridCell | null, b: GridCell | null) =>
  a === b || (a !== null && b !== null && a.row === b.row && a.col === b.col);

/**
 * Pan/zoom Canvas 2D viewport for a chip's cell grid, for chips too large for a DOM grid.
 *
 * Drag pans, the wheel or a pinch zooms around the pointer, and a double click zooms into a
 * cell. With the canvas focused, arrow keys step the selection between populated cells and
 * pan to keep it on screen, `0` fits the grid, `+` and `-` zoom, and Escape clears the
 * selection. A minimap pans the view, and one shared tooltip follows the pointer.
 */
export function ChipCanvasViewport({
  rows,
  cols,
  ariaLabel,
  draw,
  getMinimapCellFill,
  isCellPopulated,
  selectedCell,
  onSelectedCellChange,
  renderTooltip,
  describeCell,
  onSearch,
  searchPlaceholder,
  searchLabel,
  aside,
}: ChipCanvasViewportProps) {
  const wrapperRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pointersRef = useRef(new Map<number, { x: number; y: number }>());
  const pressRef = useRef<PointerPress | null>(null);
  const instructionsId = useId();
  const colors = useCanvasThemeColors();
  const { isFullscreen, toggleFullscreen } = useFullscreenPanel();

  const [measured, setMeasured] = useState<ViewportSize>({ width: 0, height: 0 });
  const viewport = measured.width > 0 && measured.height > 0 ? measured : FALLBACK_VIEWPORT;
  const [hover, setHover] = useState<HoverState | null>(null);

  // The view the user moved to, tied to the grid shape; until then (or after the grid
  // changes) the grid is fitted to the viewport, following resizes.
  const gridKey = `${rows}x${cols}`;
  const [view, setView] = useState<{ key: string; transform: ViewTransform } | null>(null);
  const fitTransform = useMemo(
    () =>
      fitGridToViewport(
        rows,
        cols,
        viewport.width,
        viewport.height,
        CELL_WORLD_SIZE,
        GAP_WORLD_SIZE,
        FIT_PADDING_PX,
      ),
    [rows, cols, viewport.width, viewport.height],
  );
  const transform = view?.key === gridKey ? view.transform : fitTransform;
  const minScale = fitTransform.scale * 0.5;
  const maxScale = Math.max(fitTransform.scale, MAX_CELL_PX / CELL_WORLD_SIZE);

  const updateTransform = useCallback(
    (next: (current: ViewTransform) => ViewTransform) => {
      setView((prev) => ({
        key: gridKey,
        transform: next(prev?.key === gridKey ? prev.transform : fitTransform),
      }));
    },
    [gridKey, fitTransform],
  );
  const fit = useCallback(() => setView(null), []);
  const zoomBy = useCallback(
    (factor: number) =>
      updateTransform((current) =>
        zoomAtPoint(current, factor, viewport.width / 2, viewport.height / 2, minScale, maxScale),
      ),
    [updateTransform, viewport.width, viewport.height, minScale, maxScale],
  );

  useLayoutEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const measure = () =>
      setMeasured((prev) =>
        prev.width === wrapper.clientWidth && prev.height === wrapper.clientHeight
          ? prev
          : { width: wrapper.clientWidth, height: wrapper.clientHeight },
      );
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(wrapper);
    return () => observer.disconnect();
  }, [isFullscreen]);

  // React's wheel listener is passive; zooming must cancel the page scroll.
  useEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const bounds = wrapper.getBoundingClientRect();
      const lines = event.deltaMode === 1 ? 16 : 1;
      // A trackpad pinch arrives as ctrl+wheel with small deltas.
      const sensitivity = event.ctrlKey ? 0.01 : 0.0015;
      const factor = Math.exp(-event.deltaY * lines * sensitivity);
      updateTransform((current) =>
        zoomAtPoint(
          current,
          factor,
          event.clientX - bounds.left,
          event.clientY - bounds.top,
          minScale,
          maxScale,
        ),
      );
    };
    wrapper.addEventListener("wheel", onWheel, { passive: false });
    return () => wrapper.removeEventListener("wheel", onWheel);
  }, [updateTransform, minScale, maxScale]);

  const cellPx = CELL_WORLD_SIZE * transform.scale;
  const pitchPx = (CELL_WORLD_SIZE + GAP_WORLD_SIZE) * transform.scale;
  const hoveredCell = hover?.cell ?? null;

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

    const ring = (cell: GridCell, color: string, width: number) => {
      const { x, y } = cellOrigin(cell.row, cell.col);
      const inset = width / 2;
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      traceRoundedRect(
        ctx,
        x - inset,
        y - inset,
        cellPx + width,
        cellPx + width,
        cellPx * 0.14 + inset,
      );
      ctx.stroke();
    };
    if (hoveredCell && !sameCell(hoveredCell, selectedCell)) {
      ctx.globalAlpha = 0.7;
      ring(hoveredCell, colors.baseContent, 1.5);
      ctx.globalAlpha = 1;
    }
    if (selectedCell) ring(selectedCell, colors.primary, Math.max(2, Math.min(4, cellPx * 0.06)));
  }, [draw, transform, viewport, rows, cols, cellPx, pitchPx, colors, hoveredCell, selectedCell]);

  const localPoint = (event: { clientX: number; clientY: number }) => {
    const bounds = wrapperRef.current?.getBoundingClientRect();
    return { x: event.clientX - (bounds?.left ?? 0), y: event.clientY - (bounds?.top ?? 0) };
  };

  const cellAt = (x: number, y: number): GridCell | null => {
    const world = screenToWorld(transform, x, y);
    const cell = hitTestGridCell(world.x, world.y, rows, cols, CELL_WORLD_SIZE, GAP_WORLD_SIZE);
    return cell && isCellPopulated(cell.row, cell.col) ? cell : null;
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
      const cell = cellAt(point.x, point.y);
      setHover((prev) => (cell ? { cell, x: point.x, y: point.y } : prev === null ? prev : null));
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
    onSelectedCellChange(cellAt(point.x, point.y));
  };

  const handleDoubleClick = (event: { clientX: number; clientY: number }) => {
    const point = localPoint(event);
    const cell = cellAt(point.x, point.y);
    if (!cell) return;
    onSelectedCellChange(cell);
    const pitch = CELL_WORLD_SIZE + GAP_WORLD_SIZE;
    const scale = clampScale(
      Math.max(transform.scale * 2, READABLE_CELL_PX / CELL_WORLD_SIZE),
      minScale,
      maxScale,
    );
    setView({
      key: gridKey,
      transform: centerOnWorldPoint(
        viewport,
        cell.col * pitch + CELL_WORLD_SIZE / 2,
        cell.row * pitch + CELL_WORLD_SIZE / 2,
        scale,
      ),
    });
  };

  const focusCell = (cell: GridCell, readable: boolean) =>
    updateTransform((current) =>
      focusCellInViewport(cell.row, cell.col, current, viewport, CELL_WORLD_SIZE, GAP_WORLD_SIZE, {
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
      const next = selectedCell
        ? stepToNextCell(selectedCell, key, rows, cols, isCellPopulated)
        : firstPopulatedCell(rows, cols, isCellPopulated);
      if (!next) return;
      onSelectedCellChange(next);
      focusCell(next, false);
    } else if (key === "0") {
      event.preventDefault();
      fit();
    } else if (key === "+" || key === "=") {
      event.preventDefault();
      zoomBy(ZOOM_STEP);
    } else if (key === "-" || key === "_") {
      event.preventDefault();
      zoomBy(1 / ZOOM_STEP);
    } else if (key === "Escape" && selectedCell) {
      onSelectedCellChange(null);
    }
  };

  const handleSearch = (query: string): boolean => {
    const target = onSearch?.(query);
    if (!target) return false;
    if (target.kind === "cell") {
      onSelectedCellChange(target.cell);
      focusCell(target.cell, true);
    } else {
      onSelectedCellChange(target.select);
      setView({
        key: gridKey,
        transform: fitCellBoundsToViewport(
          target.bounds,
          viewport,
          CELL_WORLD_SIZE,
          GAP_WORLD_SIZE,
          FIT_PADDING_PX * 2,
          Math.min(maxScale, (READABLE_CELL_PX * 1.5) / CELL_WORLD_SIZE),
        ),
      });
    }
    wrapperRef.current?.focus();
    return true;
  };

  const toggleFullscreenAndRefit = () => {
    setView(null);
    toggleFullscreen();
  };

  const tooltip = hover && renderTooltip ? renderTooltip(hover.cell) : null;
  const flipTooltip = hover !== null && hover.x > viewport.width * 0.6;

  return (
    <div className={isFullscreen ? gridFullscreenPanelClass : "flex w-full flex-col gap-2 mt-4"}>
      <ChipCanvasToolbar
        zoomPercent={Math.round(transform.scale * 100)}
        onZoomIn={() => zoomBy(ZOOM_STEP)}
        onZoomOut={() => zoomBy(1 / ZOOM_STEP)}
        onFit={fit}
        isFullscreen={isFullscreen}
        onToggleFullscreen={toggleFullscreenAndRefit}
        onSearch={onSearch ? handleSearch : undefined}
        searchPlaceholder={searchPlaceholder}
        searchLabel={searchLabel}
      />
      <div className="flex min-h-0 flex-1 flex-col gap-3 lg:flex-row">
        <div
          ref={wrapperRef}
          role="application"
          aria-roledescription="chip canvas"
          aria-label={ariaLabel}
          aria-describedby={instructionsId}
          tabIndex={0}
          className="relative min-h-[360px] min-w-0 flex-1 cursor-grab touch-none overflow-hidden rounded-box border border-base-300 bg-base-200/50 select-none active:cursor-grabbing focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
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
            onPan={(next) => setView({ key: gridKey, transform: next })}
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
        {aside && <div className="w-full shrink-0 lg:w-80">{aside}</div>}
      </div>
      <p id={instructionsId} className="sr-only">
        Arrow keys move the selection, plus and minus zoom, 0 fits the chip, Escape clears the
        selection.
      </p>
      <div aria-live="polite" className="sr-only">
        {selectedCell && describeCell ? describeCell(selectedCell) : ""}
      </div>
    </div>
  );
}
