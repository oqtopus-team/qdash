import {
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type RefObject,
} from "react";

import { Maximize2 } from "lucide-react";

import { prepareHiDpiCanvas, strokeItemRing } from "@/components/canvas/chipCanvasDraw";
import {
  firstItem,
  getCanvasLod,
  hitTestItems,
  isArrowKey,
  itemWorldRect,
  stepToNextItem,
  type ViewTransform,
} from "@/components/canvas/chipCanvasMath";
import { CELL_WORLD_SIZE, GAP_WORLD_SIZE } from "@/components/canvas/useChipCanvasCamera";
import { useCanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";

import { MetricNoteTooltipPopover } from "./MetricNoteTooltip";
import {
  OverviewCanvasExplorerDialog,
  type OverviewExplorerSource,
} from "./OverviewCanvasExplorerDialog";

const GAP_RATIO = GAP_WORLD_SIZE / CELL_WORLD_SIZE;
const MIN_CELL_PX = 4;

interface OverviewChipCanvasProps {
  /** Accessible name of the heatmap, e.g. "T1 qubit heatmap". */
  ariaLabel: string;
  /** Title of the explorer dialog. */
  title: string;
  /** Maximum cell side length in px; cells shrink to fit narrower containers. */
  maxCellSize: number;
  source: OverviewExplorerSource;
  onActivate?: (id: string) => void;
  /** Label of the explorer's activate button, e.g. "Edit pinned summary". */
  activateLabel: string;
}

/** Width of an element, following resizes; 0 until it is laid out. */
function useElementWidth(ref: RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => setWidth(element.clientWidth);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

/**
 * Fixed Canvas 2D heatmap of a chip for the Overview page, fitted to the container width and
 * never larger than `maxCellSize` per cell. It never takes the wheel, so the page keeps
 * scrolling over it; zoom and pan live in the explorer dialog its corner button opens.
 *
 * Hover or keyboard focus shows the target's value-and-notes tooltip, a click or Enter/Space
 * activates the target, and the arrow keys move the focus between targets.
 */
export function OverviewChipCanvas({
  ariaLabel,
  title,
  maxCellSize,
  source,
  onActivate,
  activateLabel,
}: OverviewChipCanvasProps) {
  const { rows, cols, draw, items, tooltipFor, describe } = source;
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const exploreButtonRef = useRef<HTMLButtonElement>(null);
  const instructionsId = useId();
  const tooltipId = useId();
  const colors = useCanvasThemeColors();
  const availableWidth = useElementWidth(containerRef);

  const pitchCols = cols + Math.max(0, cols - 1) * GAP_RATIO;
  const pitchRows = rows + Math.max(0, rows - 1) * GAP_RATIO;
  const fitCellPx = availableWidth > 0 && pitchCols > 0 ? availableWidth / pitchCols : maxCellSize;
  const cellPx = Math.max(MIN_CELL_PX, Math.min(maxCellSize, fitCellPx));
  const width = Math.round(pitchCols * cellPx);
  const height = Math.round(pitchRows * cellPx);
  const transform = useMemo<ViewTransform>(
    () => ({ scale: cellPx / CELL_WORLD_SIZE, offsetX: 0, offsetY: 0 }),
    [cellPx],
  );

  const [hoverId, setHoverId] = useState<string | null>(null);
  const [focusId, setFocusId] = useState<string | null>(null);
  const [hasFocus, setHasFocus] = useState(false);
  const [explorerOpen, setExplorerOpen] = useState(false);

  const itemsById = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const focusedItem = focusId !== null ? (itemsById.get(focusId) ?? null) : null;
  const hoveredItem = hoverId !== null ? (itemsById.get(hoverId) ?? null) : null;

  useLayoutEffect(() => {
    const ctx = prepareHiDpiCanvas(canvasRef.current, width, height);
    if (!ctx) return;
    const pitchPx = cellPx * (1 + GAP_RATIO);
    draw({
      ctx,
      transform,
      viewport: { width, height },
      visible:
        rows > 0 && cols > 0
          ? { rowStart: 0, rowEnd: rows - 1, colStart: 0, colEnd: cols - 1 }
          : null,
      lod: getCanvasLod(cellPx),
      cellPx,
      colors,
      cellOrigin: (row, col) => ({ x: col * pitchPx, y: row * pitchPx }),
    });
    if (hoveredItem && hoveredItem !== focusedItem) {
      ctx.globalAlpha = 0.7;
      strokeItemRing(ctx, hoveredItem, transform, colors.baseContent, 1.5);
      ctx.globalAlpha = 1;
    }
    if (focusedItem && hasFocus) {
      strokeItemRing(ctx, focusedItem, transform, colors.primary, Math.max(1.5, cellPx * 0.05));
    }
  }, [
    draw,
    transform,
    width,
    height,
    rows,
    cols,
    cellPx,
    colors,
    hoveredItem,
    focusedItem,
    hasFocus,
  ]);

  const itemAt = (event: MouseEvent<HTMLElement>) => {
    const bounds = canvasRef.current?.getBoundingClientRect();
    const x = event.clientX - (bounds?.left ?? 0);
    const y = event.clientY - (bounds?.top ?? 0);
    if (x < 0 || y < 0 || x > width || y > height) return null;
    return hitTestItems(
      items,
      x / transform.scale,
      y / transform.scale,
      CELL_WORLD_SIZE,
      GAP_WORLD_SIZE,
    );
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.metaKey || event.ctrlKey) return;
    const { key } = event;
    if (isArrowKey(key)) {
      event.preventDefault();
      const next = focusedItem ? stepToNextItem(items, focusedItem, key) : firstItem(items);
      if (next) setFocusId(next.id);
      setHoverId(null);
    } else if ((key === "Enter" || key === " ") && focusedItem && onActivate) {
      event.preventDefault();
      onActivate(focusedItem.id);
    } else if (key === "Escape" && (focusedItem || hoveredItem)) {
      setFocusId(null);
      setHoverId(null);
    }
  };

  // The pointer's target wins; otherwise the keyboard focus shows its tooltip.
  const tooltipItem = hoveredItem ?? (hasFocus ? focusedItem : null);
  const tooltipAnchorRef = useMemo(() => {
    if (!tooltipItem) return null;
    return {
      current: {
        getBoundingClientRect: () => {
          const box = canvasRef.current?.getBoundingClientRect();
          const rect = itemWorldRect(tooltipItem, CELL_WORLD_SIZE, GAP_WORLD_SIZE);
          return new DOMRect(
            (box?.left ?? 0) + rect.x * transform.scale,
            (box?.top ?? 0) + rect.y * transform.scale,
            rect.width * transform.scale,
            rect.height * transform.scale,
          );
        },
      },
    };
  }, [tooltipItem, transform]);
  const tooltipContent = tooltipItem ? tooltipFor(tooltipItem.id) : null;
  const describedBy =
    tooltipContent && hasFocus ? `${instructionsId} ${tooltipId}` : instructionsId;

  return (
    // Positioned so the absolutely positioned sr-only text below stays inside it.
    <div ref={containerRef} className="relative w-full">
      <div className="mb-1 flex justify-end">
        <button
          ref={exploreButtonRef}
          type="button"
          className="btn btn-ghost btn-xs btn-square text-base-content/60 hover:text-base-content"
          aria-label={`Explore ${title}`}
          title="Explore: zoom, pan, and search"
          onClick={() => setExplorerOpen(true)}
        >
          <Maximize2 className="size-3.5" aria-hidden="true" />
        </button>
      </div>
      <div
        role="application"
        aria-roledescription="chip heatmap"
        aria-label={ariaLabel}
        aria-describedby={describedBy}
        tabIndex={0}
        className={`relative mx-auto rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
          onActivate && hoveredItem ? "cursor-pointer" : ""
        }`}
        style={{ width, height, maxWidth: "100%" }}
        onPointerMove={(event) => setHoverId(itemAt(event)?.id ?? null)}
        onPointerLeave={() => setHoverId(null)}
        onClick={(event) => {
          const item = itemAt(event);
          if (!item) return;
          setFocusId(item.id);
          onActivate?.(item.id);
        }}
        onKeyDown={handleKeyDown}
        onFocus={(event) => {
          if (event.target === event.currentTarget) setHasFocus(true);
        }}
        onBlur={() => setHasFocus(false)}
      >
        <canvas
          ref={canvasRef}
          aria-hidden="true"
          data-testid="overview-chip-canvas"
          className="block"
          style={{ width, height }}
        />
      </div>
      <MetricNoteTooltipPopover
        id={tooltipId}
        anchorRef={tooltipAnchorRef}
        content={tooltipContent}
        onDismiss={() => {
          setHoverId(null);
          setFocusId(null);
        }}
      />
      <p id={instructionsId} className="sr-only top-0 left-0">
        Arrow keys move between targets
        {onActivate ? ", Enter opens the focused target" : ""}, Escape clears the focus. Open the
        explorer to zoom and search.
      </p>
      <div aria-live="polite" className="sr-only top-0 left-0">
        {hasFocus && focusedItem ? describe(focusedItem.id) : ""}
      </div>
      <OverviewCanvasExplorerDialog
        open={explorerOpen}
        onOpenChange={setExplorerOpen}
        title={title}
        source={source}
        onActivate={onActivate}
        activateLabel={activateLabel}
        returnFocusRef={exploreButtonRef}
      />
    </div>
  );
}
