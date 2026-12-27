import { vi } from "vite-plus/test";

/**
 * Gives happy-dom's canvas a 2D context that records calls, so uPlot can draw. Every element
 * reports a client width of `width` px. Undo it with `vi.restoreAllMocks()` and `vi.unstubAllGlobals()`.
 */
export function stubCanvas2d(width: number) {
  const context = {
    beginPath: vi.fn(),
    clearRect: vi.fn(),
    clip: vi.fn(),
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
  const layout = { width };
  // The stub covers only what uPlot calls, so it replaces the method instead of typing as one.
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    vi.fn<() => never>().mockReturnValue(context as never),
  );
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => layout.width);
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
