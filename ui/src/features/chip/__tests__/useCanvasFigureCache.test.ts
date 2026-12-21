// @vitest-environment happy-dom
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vite-plus/test";

import { executionFigureUrl } from "@/lib/utils/executionFiles";
import {
  figureImages,
  flushFrames,
  installFigureImageStub,
  pendingFrameCount,
} from "@/test/chipCanvas";

import { useCanvasFigureCache, type CanvasFigureCache } from "../useCanvasFigureCache";

let restoreImages: () => void;

beforeEach(() => {
  restoreImages = installFigureImageStub();
});

afterEach(() => restoreImages());

/** Request `paths` as one drawn frame would. */
function drawFrame(cache: CanvasFigureCache, paths: readonly string[]) {
  cache.beginFrame();
  return paths.map((path) => cache.getImage(path));
}

describe("useCanvasFigureCache", () => {
  it("loads a figure only when it is first requested", () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    expect(figureImages()).toHaveLength(0);

    expect(drawFrame(result.current, ["/fig/a.png", "/fig/a.png"])).toEqual([null, null]);

    expect(figureImages()).toHaveLength(1);
    expect(figureImages()[0].src).toBe(executionFigureUrl("/fig/a.png"));
  });

  it("bumps the revision once for figures that load in the same frame", () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, ["/fig/a.png", "/fig/b.png"]);
    const before = result.current;

    figureImages().forEach((image) => image.load());
    expect(pendingFrameCount()).toBe(1);
    flushFrames();

    expect(result.current.revision).toBe(1);
    expect(result.current).not.toBe(before);
    expect(drawFrame(result.current, ["/fig/a.png", "/fig/b.png"])).toEqual(figureImages());
  });

  it("evicts the least recently drawn figure that is no longer on screen", () => {
    const { result } = renderHook(() => useCanvasFigureCache(2));
    drawFrame(result.current, ["/fig/a.png", "/fig/b.png"]);
    // b drops off screen.
    drawFrame(result.current, ["/fig/a.png", "/fig/c.png"]);

    const [, evicted] = figureImages();
    expect(evicted.src).toBe("");
    expect(evicted.onload).toBeNull();
    expect(figureImages()).toHaveLength(3);

    drawFrame(result.current, ["/fig/a.png", "/fig/b.png"]);
    expect(figureImages()).toHaveLength(4);
    expect(figureImages()[3].src).toBe(executionFigureUrl("/fig/b.png"));
  });

  it("stays bounded without reloading when more figures are on screen than it holds", () => {
    const maxEntries = 3;
    const visible = ["/fig/a.png", "/fig/b.png", "/fig/c.png", "/fig/d.png"];
    const { result } = renderHook(() => useCanvasFigureCache(maxEntries));

    for (let frame = 0; frame < 5; frame++) {
      const drawn = drawFrame(result.current, visible);
      // The figure that does not fit draws as a status tile every frame.
      expect(drawn[maxEntries]).toBeNull();
      figureImages().forEach((image) => {
        if (!image.complete) image.load();
      });
      flushFrames();
    }

    expect(figureImages()).toHaveLength(maxEntries);
    expect(figureImages().every((image) => image.src !== "")).toBe(true);
    // Only the first loads redrew; later frames loaded nothing, so the redraws stopped.
    expect(result.current.revision).toBe(1);
    expect(pendingFrameCount()).toBe(0);
  });

  it("never retries a failed figure, however many others fail", () => {
    const { result } = renderHook(() => useCanvasFigureCache(2));
    const broken = ["/fig/x.png", "/fig/y.png", "/fig/z.png", "/fig/w.png"];
    broken.forEach((path, index) => {
      drawFrame(result.current, [path]);
      figureImages()[index].fail();
    });
    expect(pendingFrameCount()).toBe(0);

    expect(drawFrame(result.current, broken)).toEqual([null, null, null, null]);
    expect(figureImages()).toHaveLength(broken.length);
    // A failure frees its slot for figures that do load.
    drawFrame(result.current, ["/fig/a.png", "/fig/b.png"]);
    expect(figureImages()).toHaveLength(broken.length + 2);
  });

  it("drops a pending redraw and ignores late loads after unmount", () => {
    const { result, unmount } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, ["/fig/a.png", "/fig/b.png"]);
    const [first, second] = figureImages();

    act(() => first.load());
    expect(pendingFrameCount()).toBe(1);
    unmount();

    expect(pendingFrameCount()).toBe(0);
    expect(second.onload).toBeNull();
    second.load();
    expect(pendingFrameCount()).toBe(0);
  });
});
