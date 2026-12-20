/**
 * Pure geometry for the chip canvas: a grid of square cells laid out in world units and drawn
 * through a pan/zoom transform. Screen coordinates are CSS pixels relative to the canvas.
 *
 * A cell at `(row, col)` occupies `[col * pitch, col * pitch + cellSize]` horizontally, where
 * `pitch = cellSize + gap`, and the same vertically.
 */

/** Pan/zoom transform: `screen = world * scale + offset`. */
export interface ViewTransform {
  scale: number;
  offsetX: number;
  offsetY: number;
}

/** Size of the drawing surface in CSS pixels. */
export interface ViewportSize {
  width: number;
  height: number;
}

export interface GridCell {
  row: number;
  col: number;
}

/** Inclusive cell range. */
export interface CellBounds {
  rowStart: number;
  rowEnd: number;
  colStart: number;
  colEnd: number;
}

export type CanvasLod = "overview" | "compact" | "detail";

/** Screen size of a cell at which compact text (QID and value) appears. */
const LOD_COMPACT_MIN_PX = 24;
/** Screen size of a cell at which full detail (stddev, unit, MUX labels) appears. */
const LOD_DETAIL_MIN_PX = 56;

export function worldToScreen(
  transform: ViewTransform,
  worldX: number,
  worldY: number,
): { x: number; y: number } {
  return {
    x: worldX * transform.scale + transform.offsetX,
    y: worldY * transform.scale + transform.offsetY,
  };
}

export function screenToWorld(
  transform: ViewTransform,
  screenX: number,
  screenY: number,
): { x: number; y: number } {
  return {
    x: (screenX - transform.offsetX) / transform.scale,
    y: (screenY - transform.offsetY) / transform.scale,
  };
}

/** World extent of a `rows` x `cols` grid; no trailing gap. */
export function gridWorldSize(
  rows: number,
  cols: number,
  cellWorldSize: number,
  gapWorldSize: number,
): { width: number; height: number } {
  const pitch = cellWorldSize + gapWorldSize;
  return {
    width: Math.max(0, cols * pitch - gapWorldSize),
    height: Math.max(0, rows * pitch - gapWorldSize),
  };
}

export function clampScale(scale: number, minScale: number, maxScale: number): number {
  return Math.min(maxScale, Math.max(minScale, scale));
}

/** A transform that shows the world rectangle centered and fully inside the viewport. */
function fitWorldRect(
  rect: { x: number; y: number; width: number; height: number },
  viewportWidth: number,
  viewportHeight: number,
  paddingPx: number,
): ViewTransform {
  const availableWidth = Math.max(1, viewportWidth - paddingPx * 2);
  const availableHeight = Math.max(1, viewportHeight - paddingPx * 2);
  const scale =
    rect.width > 0 && rect.height > 0
      ? Math.min(availableWidth / rect.width, availableHeight / rect.height)
      : 1;
  return {
    scale,
    offsetX: viewportWidth / 2 - (rect.x + rect.width / 2) * scale,
    offsetY: viewportHeight / 2 - (rect.y + rect.height / 2) * scale,
  };
}

/** A transform that shows the whole grid, centered, with `paddingPx` of margin. */
export function fitGridToViewport(
  rows: number,
  cols: number,
  viewportWidth: number,
  viewportHeight: number,
  cellWorldSize: number,
  gapWorldSize: number,
  paddingPx: number,
): ViewTransform {
  const { width, height } = gridWorldSize(rows, cols, cellWorldSize, gapWorldSize);
  return fitWorldRect({ x: 0, y: 0, width, height }, viewportWidth, viewportHeight, paddingPx);
}

/** A transform that shows an inclusive block of cells, centered, with `paddingPx` of margin. */
export function fitCellBoundsToViewport(
  bounds: CellBounds,
  viewport: ViewportSize,
  cellWorldSize: number,
  gapWorldSize: number,
  paddingPx: number,
  maxScale: number,
): ViewTransform {
  const pitch = cellWorldSize + gapWorldSize;
  const rect = {
    x: bounds.colStart * pitch,
    y: bounds.rowStart * pitch,
    width: (bounds.colEnd - bounds.colStart + 1) * pitch - gapWorldSize,
    height: (bounds.rowEnd - bounds.rowStart + 1) * pitch - gapWorldSize,
  };
  const fitted = fitWorldRect(rect, viewport.width, viewport.height, paddingPx);
  if (fitted.scale <= maxScale) return fitted;
  return centerOnWorldPoint(viewport, rect.x + rect.width / 2, rect.y + rect.height / 2, maxScale);
}

/**
 * Zoom by `zoomFactor` while keeping the world point under the anchor (for example the cursor)
 * fixed on screen.
 */
export function zoomAtPoint(
  transform: ViewTransform,
  zoomFactor: number,
  anchorX: number,
  anchorY: number,
  minScale: number,
  maxScale: number,
): ViewTransform {
  const scale = clampScale(transform.scale * zoomFactor, minScale, maxScale);
  const world = screenToWorld(transform, anchorX, anchorY);
  return {
    scale,
    offsetX: anchorX - world.x * scale,
    offsetY: anchorY - world.y * scale,
  };
}

/** A transform at `scale` that puts the world point at the viewport center. */
export function centerOnWorldPoint(
  viewport: ViewportSize,
  worldX: number,
  worldY: number,
  scale: number,
): ViewTransform {
  return {
    scale,
    offsetX: viewport.width / 2 - worldX * scale,
    offsetY: viewport.height / 2 - worldY * scale,
  };
}

/**
 * The cells that intersect the viewport, for culling, or null when none do. A cell partly
 * on screen counts as visible.
 */
export function getVisibleCellBounds(
  transform: ViewTransform,
  viewport: ViewportSize,
  rows: number,
  cols: number,
  cellWorldSize: number,
  gapWorldSize: number,
): CellBounds | null {
  if (rows <= 0 || cols <= 0) return null;
  const pitch = cellWorldSize + gapWorldSize;
  const topLeft = screenToWorld(transform, 0, 0);
  const bottomRight = screenToWorld(transform, viewport.width, viewport.height);
  // A cell starting at k * pitch is visible when it ends after the left edge and starts
  // before the right edge.
  const colStart = Math.max(0, Math.floor((topLeft.x + gapWorldSize) / pitch));
  const rowStart = Math.max(0, Math.floor((topLeft.y + gapWorldSize) / pitch));
  const colEnd = Math.min(cols - 1, Math.ceil(bottomRight.x / pitch) - 1);
  const rowEnd = Math.min(rows - 1, Math.ceil(bottomRight.y / pitch) - 1);
  if (colStart > colEnd || rowStart > rowEnd) return null;
  return { rowStart, rowEnd, colStart, colEnd };
}

/** Semantic zoom level for a cell drawn `cellScreenSizePx` wide. */
export function getCanvasLod(cellScreenSizePx: number): CanvasLod {
  if (cellScreenSizePx >= LOD_DETAIL_MIN_PX) return "detail";
  if (cellScreenSizePx >= LOD_COMPACT_MIN_PX) return "compact";
  return "overview";
}

/** The cell under a world point, or null outside the grid or in a gap between cells. */
export function hitTestGridCell(
  worldX: number,
  worldY: number,
  rows: number,
  cols: number,
  cellWorldSize: number,
  gapWorldSize: number,
): GridCell | null {
  if (worldX < 0 || worldY < 0) return null;
  const pitch = cellWorldSize + gapWorldSize;
  const col = Math.floor(worldX / pitch);
  const row = Math.floor(worldY / pitch);
  if (row >= rows || col >= cols) return null;
  if (worldX - col * pitch > cellWorldSize || worldY - row * pitch > cellWorldSize) return null;
  return { row, col };
}

/** World-to-minimap placement: the whole grid, scaled to fit and centered in the minimap. */
export interface MinimapLayout {
  width: number;
  height: number;
  scale: number;
  offsetX: number;
  offsetY: number;
}

/**
 * Size the minimap to the grid's aspect ratio within `maxWidth` x `maxHeight` and place the
 * grid inside it with `paddingPx` of margin.
 */
export function computeMinimapLayout(
  worldWidth: number,
  worldHeight: number,
  maxWidth: number,
  maxHeight: number,
  paddingPx: number,
): MinimapLayout {
  const safeWidth = Math.max(1, worldWidth);
  const safeHeight = Math.max(1, worldHeight);
  const scale = Math.min(
    Math.max(1, maxWidth - paddingPx * 2) / safeWidth,
    Math.max(1, maxHeight - paddingPx * 2) / safeHeight,
  );
  const width = Math.round(safeWidth * scale + paddingPx * 2);
  const height = Math.round(safeHeight * scale + paddingPx * 2);
  return {
    width,
    height,
    scale,
    offsetX: (width - safeWidth * scale) / 2,
    offsetY: (height - safeHeight * scale) / 2,
  };
}

/** The main viewport's visible world area, in minimap pixels. */
export function minimapViewportRect(
  transform: ViewTransform,
  viewport: ViewportSize,
  layout: MinimapLayout,
): { x: number; y: number; width: number; height: number } {
  const topLeft = screenToWorld(transform, 0, 0);
  return {
    x: layout.offsetX + topLeft.x * layout.scale,
    y: layout.offsetY + topLeft.y * layout.scale,
    width: (viewport.width / transform.scale) * layout.scale,
    height: (viewport.height / transform.scale) * layout.scale,
  };
}

/** The transform that centers the main viewport on the world point under a minimap point. */
export function panToMinimapPoint(
  minimapX: number,
  minimapY: number,
  layout: MinimapLayout,
  transform: ViewTransform,
  viewport: ViewportSize,
): ViewTransform {
  const worldX = (minimapX - layout.offsetX) / layout.scale;
  const worldY = (minimapY - layout.offsetY) / layout.scale;
  return centerOnWorldPoint(viewport, worldX, worldY, transform.scale);
}

interface FocusCellOptions {
  /** Zoom in until a cell is at least this many pixels wide; 0 keeps the current scale. */
  minCellScreenPx?: number;
  maxScale: number;
  /** Margin in pixels the cell must keep from the viewport edges before the view pans. */
  marginPx?: number;
  /** Center the cell even when it is already on screen. */
  center?: boolean;
}

/**
 * Pan, and optionally zoom, so a cell is readable on screen: used by search jumps and by
 * arrow-key navigation. A cell already on screen at a readable size leaves the view alone.
 */
export function focusCellInViewport(
  row: number,
  col: number,
  transform: ViewTransform,
  viewport: ViewportSize,
  cellWorldSize: number,
  gapWorldSize: number,
  { minCellScreenPx = 0, maxScale, marginPx = 16, center = false }: FocusCellOptions,
): ViewTransform {
  const pitch = cellWorldSize + gapWorldSize;
  const centerX = col * pitch + cellWorldSize / 2;
  const centerY = row * pitch + cellWorldSize / 2;
  const readableScale = Math.min(maxScale, minCellScreenPx / cellWorldSize);
  if (transform.scale < readableScale) {
    return centerOnWorldPoint(viewport, centerX, centerY, readableScale);
  }
  if (center) return centerOnWorldPoint(viewport, centerX, centerY, transform.scale);

  const topLeft = worldToScreen(transform, col * pitch, row * pitch);
  const cellPx = cellWorldSize * transform.scale;
  const margin = Math.min(
    marginPx,
    Math.max(0, (Math.min(viewport.width, viewport.height) - cellPx) / 2),
  );
  let { offsetX, offsetY } = transform;
  if (topLeft.x < margin) offsetX += margin - topLeft.x;
  else if (topLeft.x + cellPx > viewport.width - margin)
    offsetX -= topLeft.x + cellPx - (viewport.width - margin);
  if (topLeft.y < margin) offsetY += margin - topLeft.y;
  else if (topLeft.y + cellPx > viewport.height - margin)
    offsetY -= topLeft.y + cellPx - (viewport.height - margin);
  return { scale: transform.scale, offsetX, offsetY };
}

type ArrowKey = "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight";

const ARROW_STEPS: Record<ArrowKey, GridCell> = {
  ArrowUp: { row: -1, col: 0 },
  ArrowDown: { row: 1, col: 0 },
  ArrowLeft: { row: 0, col: -1 },
  ArrowRight: { row: 0, col: 1 },
};

export function isArrowKey(key: string): key is ArrowKey {
  return key in ARROW_STEPS;
}

// Sideways distance costs more than forward distance, so the fallback prefers cells that lie
// along the arrow's direction over ones far off to the side.
const PERPENDICULAR_WEIGHT = 2;

/**
 * The next populated cell from `from` in the arrow's direction, or null when that side of the
 * grid holds none. The nearest populated cell in the same row or column wins, so a dense grid
 * moves predictably. Otherwise the nearest populated cell strictly on the arrow's side is
 * taken, so a sparse layout (populated `(0,0)` and `(1,1)`) never traps the selection.
 */
export function stepToNextCell(
  from: GridCell,
  key: ArrowKey,
  rows: number,
  cols: number,
  isPopulated: (row: number, col: number) => boolean,
): GridCell | null {
  const step = ARROW_STEPS[key];
  let row = from.row + step.row;
  let col = from.col + step.col;
  while (row >= 0 && row < rows && col >= 0 && col < cols) {
    if (isPopulated(row, col)) return { row, col };
    row += step.row;
    col += step.col;
  }

  let best: GridCell | null = null;
  let bestCost = Infinity;
  let bestPerpendicular = Infinity;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const primary = (r - from.row) * step.row + (c - from.col) * step.col;
      if (primary <= 0 || !isPopulated(r, c)) continue;
      const perpendicular = step.row !== 0 ? Math.abs(c - from.col) : Math.abs(r - from.row);
      const cost = primary + perpendicular * PERPENDICULAR_WEIGHT;
      if (cost < bestCost || (cost === bestCost && perpendicular < bestPerpendicular)) {
        best = { row: r, col: c };
        bestCost = cost;
        bestPerpendicular = perpendicular;
      }
    }
  }
  return best;
}

/**
 * One step of a two-finger gesture: zoom by `zoomFactor` around the previous midpoint, then
 * move by the midpoint's travel. The world point that was under the fingers stays under them.
 */
export function pinchZoomPan(
  transform: ViewTransform,
  prevMid: { x: number; y: number },
  nextMid: { x: number; y: number },
  zoomFactor: number,
  minScale: number,
  maxScale: number,
): ViewTransform {
  const zoomed = zoomAtPoint(transform, zoomFactor, prevMid.x, prevMid.y, minScale, maxScale);
  return {
    scale: zoomed.scale,
    offsetX: zoomed.offsetX + (nextMid.x - prevMid.x),
    offsetY: zoomed.offsetY + (nextMid.y - prevMid.y),
  };
}

/** The first populated cell in row-major order, where keyboard navigation starts. */
export function firstPopulatedCell(
  rows: number,
  cols: number,
  isPopulated: (row: number, col: number) => boolean,
): GridCell | null {
  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      if (isPopulated(row, col)) return { row, col };
    }
  }
  return null;
}
