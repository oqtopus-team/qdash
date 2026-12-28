import { vi } from "vite-plus/test";

/**
 * Gives happy-dom's canvas a 2D context that records calls, so uPlot can draw. Every element
 * reports a client size of `width` by `height` px. Undo it with `vi.restoreAllMocks()` and `vi.unstubAllGlobals()`.
 */
export function stubCanvas2d(width: number, height = 200) {
  const context = {
    arc: vi.fn(),
    beginPath: vi.fn(),
    clearRect: vi.fn(),
    clip: vi.fn(),
    closePath: vi.fn(),
    fill: vi.fn(),
    fillText: vi.fn(),
    lineTo: vi.fn(),
    measureText: () => ({ width: 10 }),
    moveTo: vi.fn(),
    rect: vi.fn(),
    restore: vi.fn(),
    rotate: vi.fn(),
    save: vi.fn(),
    setLineDash: vi.fn(),
    stroke: vi.fn(),
    translate: vi.fn(),
    strokeStyle: "",
  };
  const layout = { width, height };
  // The stub covers only what uPlot calls, so it replaces the method instead of typing as one.
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    vi.fn<() => never>().mockReturnValue(context as never),
  );
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => layout.width);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => layout.height);
  vi.stubGlobal(
    "Path2D",
    class {
      moveTo() {}
      lineTo() {}
      rect() {}
    },
  );
  return { context, layout };
}
