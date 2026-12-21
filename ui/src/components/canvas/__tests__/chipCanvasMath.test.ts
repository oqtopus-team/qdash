import { describe, expect, it } from "vite-plus/test";

import {
  computeMinimapLayout,
  firstItem,
  fitCellBoundsToViewport,
  fitGridToViewport,
  focusCellInViewport,
  getCanvasLod,
  getVisibleCellBounds,
  gridWorldSize,
  hitTestItems,
  itemWorldRect,
  minimapViewportRect,
  panToMinimapPoint,
  pinchZoomPan,
  screenToWorld,
  stepToNextItem,
  worldToScreen,
  zoomAtPoint,
  type ChipCanvasItem,
  type ViewTransform,
} from "../chipCanvasMath";

const CELL = 60;
const GAP = 6;
const PITCH = CELL + GAP;
const VIEWPORT = { width: 800, height: 600 };

describe("coordinate transforms", () => {
  it("round-trips world and screen points", () => {
    const transform: ViewTransform = { scale: 2.5, offsetX: -40, offsetY: 120 };
    const screen = worldToScreen(transform, 10, 20);
    expect(screen).toEqual({ x: -15, y: 170 });
    expect(screenToWorld(transform, screen.x, screen.y)).toEqual({ x: 10, y: 20 });
  });

  it("measures the grid without a trailing gap", () => {
    expect(gridWorldSize(2, 3, CELL, GAP)).toEqual({
      width: 3 * PITCH - GAP,
      height: 2 * PITCH - GAP,
    });
  });
});

describe("fitGridToViewport", () => {
  it("fits the limiting axis and centers the grid", () => {
    const fit = fitGridToViewport(12, 12, 800, 600, CELL, GAP, 20);
    const world = gridWorldSize(12, 12, CELL, GAP);
    expect(fit.scale).toBeCloseTo(560 / world.height);
    const topLeft = worldToScreen(fit, 0, 0);
    const bottomRight = worldToScreen(fit, world.width, world.height);
    expect(topLeft.y).toBeCloseTo(20);
    expect(bottomRight.y).toBeCloseTo(580);
    expect((topLeft.x + bottomRight.x) / 2).toBeCloseTo(400);
  });

  it("shows a 32x32 chip whole, at overview size", () => {
    const fit = fitGridToViewport(32, 32, 800, 600, CELL, GAP, 24);
    expect(getCanvasLod(CELL * fit.scale)).toBe("overview");
    expect(getVisibleCellBounds(fit, VIEWPORT, 32, 32, CELL, GAP)).toEqual({
      rowStart: 0,
      rowEnd: 31,
      colStart: 0,
      colEnd: 31,
    });
  });

  it("fits a block of cells and caps the zoom", () => {
    const bounds = { rowStart: 4, rowEnd: 5, colStart: 6, colEnd: 7 };
    const capped = fitCellBoundsToViewport(bounds, VIEWPORT, CELL, GAP, 24, 2);
    expect(capped.scale).toBe(2);
    const center = worldToScreen(
      capped,
      6 * PITCH + (2 * PITCH - GAP) / 2,
      4 * PITCH + (2 * PITCH - GAP) / 2,
    );
    expect(center.x).toBeCloseTo(400);
    expect(center.y).toBeCloseTo(300);
  });
});

describe("zoomAtPoint", () => {
  it("keeps the world point under the cursor fixed", () => {
    const start: ViewTransform = { scale: 1, offsetX: 30, offsetY: -50 };
    const anchor = { x: 250, y: 180 };
    const before = screenToWorld(start, anchor.x, anchor.y);
    const zoomed = zoomAtPoint(start, 2, anchor.x, anchor.y, 0.1, 10);
    expect(zoomed.scale).toBe(2);
    const after = screenToWorld(zoomed, anchor.x, anchor.y);
    expect(after.x).toBeCloseTo(before.x);
    expect(after.y).toBeCloseTo(before.y);
  });

  it("clamps the scale to its bounds", () => {
    const start: ViewTransform = { scale: 1, offsetX: 0, offsetY: 0 };
    expect(zoomAtPoint(start, 100, 0, 0, 0.5, 3).scale).toBe(3);
    expect(zoomAtPoint(start, 0.01, 0, 0, 0.5, 3).scale).toBe(0.5);
  });
});

describe("getCanvasLod", () => {
  it.each([
    [10, "overview"],
    [23.9, "overview"],
    [24, "compact"],
    [55.9, "compact"],
    [56, "detail"],
    [200, "detail"],
  ])("a %spx cell draws at %s", (px, lod) => {
    expect(getCanvasLod(px)).toBe(lod);
  });
});

describe("getVisibleCellBounds", () => {
  it("culls a zoomed-in 32x32 chip to the cells on screen", () => {
    // Cells 1.5x their world size, scrolled so cell (10, 10) sits at the top-left corner.
    const transform: ViewTransform = {
      scale: 1.5,
      offsetX: -10 * PITCH * 1.5,
      offsetY: -10 * PITCH * 1.5,
    };
    const bounds = getVisibleCellBounds(transform, VIEWPORT, 32, 32, CELL, GAP);
    expect(bounds).toEqual({
      rowStart: 10,
      rowEnd: 10 + Math.ceil(600 / (PITCH * 1.5)) - 1,
      colStart: 10,
      colEnd: 10 + Math.ceil(800 / (PITCH * 1.5)) - 1,
    });
    const count = (bounds!.rowEnd - bounds!.rowStart + 1) * (bounds!.colEnd - bounds!.colStart + 1);
    expect(count).toBeLessThan(100);
  });

  it("counts a partly visible cell and stops at the grid edge", () => {
    const transform: ViewTransform = { scale: 1, offsetX: -(31 * PITCH + 50), offsetY: 0 };
    expect(getVisibleCellBounds(transform, VIEWPORT, 32, 32, CELL, GAP)).toMatchObject({
      colStart: 31,
      colEnd: 31,
    });
  });

  it("returns null when the grid is off screen", () => {
    const transform: ViewTransform = { scale: 1, offsetX: 5000, offsetY: 0 };
    expect(getVisibleCellBounds(transform, VIEWPORT, 32, 32, CELL, GAP)).toBeNull();
  });
});

/** One full-cell item per populated cell, keyed "row,col". */
function gridItems(
  rows: number,
  cols: number,
  populated: (row: number, col: number) => boolean,
): ChipCanvasItem[] {
  const items: ChipCanvasItem[] = [];
  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      if (populated(row, col))
        items.push({ id: `${row},${col}`, row, col, halfWidth: 0.5, halfHeight: 0.5 });
    }
  }
  return items;
}

const cellItem = (row: number, col: number): ChipCanvasItem => ({
  id: `${row},${col}`,
  row,
  col,
  halfWidth: 0.5,
  halfHeight: 0.5,
});

describe("hitTestItems", () => {
  const all = gridItems(32, 32, () => true);

  it("finds the cell under a world point", () => {
    expect(hitTestItems(all, PITCH * 3 + 5, PITCH * 7 + 59, CELL, GAP)?.id).toBe("7,3");
  });

  it("misses gaps and points outside the grid", () => {
    expect(hitTestItems(all, CELL + 2, 10, CELL, GAP)).toBeNull();
    expect(hitTestItems(all, -1, 10, CELL, GAP)).toBeNull();
    expect(hitTestItems(all, 32 * PITCH + 1, 10, CELL, GAP)).toBeNull();
  });

  it("prefers a coupling badge over the cells it overlaps", () => {
    const badge: ChipCanvasItem = {
      id: "0-1",
      row: 0,
      col: 0.5,
      halfWidth: 0.375,
      halfHeight: 0.25,
    };
    const rect = itemWorldRect(badge, CELL, GAP);
    expect(rect.x + rect.width / 2).toBeCloseTo(PITCH / 2 + CELL / 2);
    const items = [cellItem(0, 0), cellItem(0, 1), badge];
    // Inside cell (0,0) and the badge: the smaller badge wins.
    expect(hitTestItems(items, CELL - 5, CELL / 2, CELL, GAP)?.id).toBe("0-1");
    // In the gap between the cells, only the badge is hit.
    expect(hitTestItems(items, CELL + GAP / 2, CELL / 2, CELL, GAP)?.id).toBe("0-1");
    // Outside the badge, the cell is hit.
    expect(hitTestItems(items, 5, 5, CELL, GAP)?.id).toBe("0,0");
  });
});

describe("minimap", () => {
  it("keeps the grid's aspect ratio inside the bounds", () => {
    const world = gridWorldSize(12, 24, CELL, GAP);
    const layout = computeMinimapLayout(world.width, world.height, 176, 132, 6);
    expect(layout.width).toBeLessThanOrEqual(176);
    expect(layout.height).toBeLessThanOrEqual(132);
    // Both axes share one scale, and the wider axis fills the width.
    expect(world.width * layout.scale).toBeCloseTo(176 - 12);
    expect(world.height * layout.scale).toBeLessThan(132 - 12);
  });

  it("maps the viewport rectangle and pans back to it", () => {
    const world = gridWorldSize(32, 32, CELL, GAP);
    const layout = computeMinimapLayout(world.width, world.height, 160, 160, 0);
    const transform: ViewTransform = { scale: 1, offsetX: -400, offsetY: -300 };
    const rect = minimapViewportRect(transform, VIEWPORT, layout);
    expect(rect.x).toBeCloseTo(layout.offsetX + 400 * layout.scale);
    expect(rect.width).toBeCloseTo(800 * layout.scale);

    const panned = panToMinimapPoint(
      rect.x + rect.width / 2,
      rect.y + rect.height / 2,
      layout,
      transform,
      VIEWPORT,
    );
    expect(panned.offsetX).toBeCloseTo(transform.offsetX);
    expect(panned.offsetY).toBeCloseTo(transform.offsetY);
  });
});

describe("pinchZoomPan", () => {
  const start: ViewTransform = { scale: 1.5, offsetX: -120, offsetY: 40 };

  it("keeps the world point under the old midpoint under the new one", () => {
    const prevMid = { x: 100, y: 200 };
    const nextMid = { x: 100, y: 300 };
    const anchored = screenToWorld(start, prevMid.x, prevMid.y);

    const next = pinchZoomPan(start, prevMid, nextMid, 1.6, 0.1, 10);

    expect(next.scale).toBeCloseTo(2.4);
    const landed = worldToScreen(next, anchored.x, anchored.y);
    expect(landed.x).toBeCloseTo(nextMid.x);
    expect(landed.y).toBeCloseTo(nextMid.y);
  });

  it("stays anchored when the scale clamps", () => {
    const prevMid = { x: 40, y: 60 };
    const nextMid = { x: 90, y: 20 };
    const anchored = screenToWorld(start, prevMid.x, prevMid.y);

    const next = pinchZoomPan(start, prevMid, nextMid, 100, 0.1, 3);

    expect(next.scale).toBe(3);
    const landed = worldToScreen(next, anchored.x, anchored.y);
    expect(landed.x).toBeCloseTo(nextMid.x);
    expect(landed.y).toBeCloseTo(nextMid.y);
  });
});

describe("focusCellInViewport", () => {
  const overview = fitGridToViewport(32, 32, 800, 600, CELL, GAP, 24);

  it("zooms to a readable size and centers the cell", () => {
    const focused = focusCellInViewport(20, 5, overview, VIEWPORT, CELL, GAP, {
      minCellScreenPx: 96,
      maxScale: 4,
    });
    expect(CELL * focused.scale).toBeCloseTo(96);
    const center = worldToScreen(focused, 5 * PITCH + CELL / 2, 20 * PITCH + CELL / 2);
    expect(center.x).toBeCloseTo(400);
    expect(center.y).toBeCloseTo(300);
  });

  it("leaves a visible cell alone and pans just enough for an off-screen one", () => {
    const transform: ViewTransform = { scale: 1, offsetX: 0, offsetY: 0 };
    expect(focusCellInViewport(1, 1, transform, VIEWPORT, CELL, GAP, { maxScale: 4 })).toEqual(
      transform,
    );

    const panned = focusCellInViewport(0, 15, transform, VIEWPORT, CELL, GAP, {
      maxScale: 4,
      marginPx: 16,
    });
    const right = worldToScreen(panned, 15 * PITCH + CELL, 0).x;
    expect(right).toBeCloseTo(800 - 16);
    expect(panned.scale).toBe(1);
  });
});

describe("keyboard stepping", () => {
  const step = (
    items: ChipCanvasItem[],
    from: ChipCanvasItem,
    key: "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight",
  ) => stepToNextItem(items, from, key)?.id ?? null;

  it("skips empty cells and stops at the edge", () => {
    // A 4x4 grid with an empty column 1.
    const items = gridItems(4, 4, (_row, col) => col !== 1);
    expect(step(items, cellItem(2, 0), "ArrowRight")).toBe("2,2");
    expect(step(items, cellItem(0, 3), "ArrowRight")).toBeNull();
    expect(step(items, cellItem(0, 3), "ArrowDown")).toBe("1,3");
    expect(step(items, cellItem(0, 0), "ArrowUp")).toBeNull();
  });

  it("reaches diagonal cells in a sparse layout and comes back", () => {
    const items = [cellItem(0, 0), cellItem(1, 1)];

    expect(step(items, cellItem(0, 0), "ArrowRight")).toBe("1,1");
    expect(step(items, cellItem(0, 0), "ArrowDown")).toBe("1,1");
    expect(step(items, cellItem(1, 1), "ArrowLeft")).toBe("0,0");
    expect(step(items, cellItem(1, 1), "ArrowUp")).toBe("0,0");
    // Nothing lies strictly on these sides.
    expect(step(items, cellItem(0, 0), "ArrowLeft")).toBeNull();
    expect(step(items, cellItem(1, 1), "ArrowRight")).toBeNull();
  });

  it("prefers the same row, then the nearest item along the arrow", () => {
    const items = [cellItem(0, 5), cellItem(1, 2), cellItem(3, 1)];
    // Same row wins even when a diagonal cell is closer.
    expect(step(items, cellItem(0, 0), "ArrowRight")).toBe("0,5");
    // Without a same-column cell, the one less off to the side wins.
    expect(step(items, cellItem(0, 0), "ArrowDown")).toBe("3,1");
  });

  it("steps along coupling midpoints and reaches off-row ones", () => {
    // Couplings of a 2x2 chip: 0-1 and 2-3 horizontal, 0-2 and 1-3 vertical.
    const coupling = (id: string, row: number, col: number): ChipCanvasItem => ({
      id,
      row,
      col,
      halfWidth: 0.375,
      halfHeight: 0.25,
    });
    const items = [
      coupling("0-1", 0, 0.5),
      coupling("2-3", 1, 0.5),
      coupling("0-2", 0.5, 0),
      coupling("1-3", 0.5, 1),
    ];
    expect(step(items, items[0], "ArrowDown")).toBe("2-3");
    expect(step(items, items[2], "ArrowRight")).toBe("1-3");
    // No coupling sits on row 0 to the right of 0-1; the nearest one on that side is 1-3.
    expect(step(items, items[0], "ArrowRight")).toBe("1-3");
    expect(step(items, items[3], "ArrowLeft")).toBe("0-2");
  });

  it("starts from the top-left item", () => {
    expect(firstItem(gridItems(4, 4, (row) => row > 1))?.id).toBe("2,0");
    expect(firstItem([])).toBeNull();
  });
});
