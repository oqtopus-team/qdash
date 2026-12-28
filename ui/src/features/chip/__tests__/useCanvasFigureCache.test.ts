// @vitest-environment happy-dom
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { executionFigureUrl } from "@/lib/utils/executionFiles";
import {
  figureImages,
  flushFrames,
  installCanvasContextStub,
  installFigureImageStub,
  loadedImageElement,
  pendingFrameCount,
} from "@/test/chipCanvas";
import { deferred } from "@/test/deferred";

import type { CellFigure } from "../cellFigure";
import { useCanvasFigureCache, type CanvasFigureCache } from "../useCanvasFigureCache";

const { loadCellThumbnail } = vi.hoisted(() => ({ loadCellThumbnail: vi.fn() }));

vi.mock("../cellThumbnail", () => ({ loadCellThumbnail }));

let restoreImages: () => void;

beforeEach(() => {
  restoreImages = installFigureImageStub();
});

afterEach(() => restoreImages());

/**
 * Request figures as one drawn frame would, on square cards of `cardPx` device pixels; a string
 * is the path of a stored one.
 */
function drawFrame(
  cache: CanvasFigureCache,
  figures: readonly (string | CellFigure)[],
  cardPx = 100,
) {
  cache.beginFrame();
  const images = figures.map((figure) =>
    cache.getImage(
      typeof figure === "string" ? { kind: "file", key: figure, path: figure } : figure,
      cardPx,
      cardPx,
    ),
  );
  cache.endFrame();
  return images;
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

describe("useCanvasFigureCache downscaled copies", () => {
  let restoreCanvas: () => void;

  beforeEach(() => {
    restoreCanvas = installCanvasContextStub();
    vi.stubGlobal("Image", function Image() {
      return loadedImageElement(1400, 1000);
    });
  });

  afterEach(() => restoreCanvas());

  /** Draw a loaded figure 100 device pixels wide and return the copy that was drawn. */
  function drawScaled(cache: CanvasFigureCache, path: string) {
    const figure: CellFigure = { kind: "file", key: path, path };
    cache.beginFrame();
    // The first request starts the load, which the stub has already finished.
    cache.getImage(figure, 100, 100);
    const source = cache.getScaledSource(cache.getImage(figure, 100, 100)!, 100, 71);
    cache.endFrame();
    expect(source).toBeInstanceOf(HTMLCanvasElement);
    return source as HTMLCanvasElement;
  }

  it("reuses a copy across frames and frees it on eviction and unmount", () => {
    const { result, unmount } = renderHook(() => useCanvasFigureCache(1));
    const first = drawScaled(result.current, "/fig/a.png");
    expect(first.width).toBe(175);
    expect(drawScaled(result.current, "/fig/a.png")).toBe(first);

    const second = drawScaled(result.current, "/fig/b.png");
    expect([first.width, first.height]).toEqual([0, 0]);
    expect(second.width).toBe(175);

    unmount();
    expect([second.width, second.height]).toEqual([0, 0]);
  });
});

describe("useCanvasFigureCache thumbnails", () => {
  const thumbnail = (taskId: string): CellFigure => ({ kind: "thumbnail", key: taskId, taskId });
  const [a, b, c] = ["a", "b", "c"].map(thumbnail);

  let answers: Map<string, { signal: AbortSignal; finish: () => Promise<void>; fail: () => void }>;
  const revokeObjectURL = vi.fn();

  beforeEach(() => {
    answers = new Map();
    loadCellThumbnail
      .mockReset()
      .mockImplementation((taskId: string, signal: AbortSignal, variant: string) => {
        const { promise, resolve, reject } = deferred<Blob>();
        const finish = async () => {
          resolve(new Blob([taskId]));
          await promise;
        };
        const id = variant === "preview" ? `${taskId}:preview` : taskId;
        answers.set(id, { signal, finish, fail: () => reject(new Error("down")) });
        return promise;
      });
    revokeObjectURL.mockReset();
    vi.spyOn(URL, "createObjectURL").mockImplementation(
      () => `blob:${vi.mocked(URL.createObjectURL).mock.calls.length}`,
    );
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(revokeObjectURL);
  });

  afterEach(() => vi.restoreAllMocks());

  /** Finish the request and the decoding of a figure, by default a thumbnail, then the redraw. */
  async function load(id: string, width = 192, height = 144) {
    await answers.get(id)!.finish();
    figureImages().forEach((image) => {
      if (image.src && !image.complete) image.load(width, height);
    });
    flushFrames();
  }

  it("keeps the thumbnail on cards it fills and until the preview of a larger one loads", async () => {
    const { result, unmount } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a], 400);
    // The preview waits for the thumbnail, which shows sooner.
    expect([...answers.keys()]).toEqual(["a"]);
    await load("a");
    const [small] = figureImages();

    expect(drawFrame(result.current, [a], 192)).toEqual([small]);
    expect([...answers.keys()]).toEqual(["a"]);

    expect(drawFrame(result.current, [a], 193)).toEqual([small]);
    expect([...answers.keys()]).toEqual(["a", "a:preview"]);
    await load("a:preview", 840, 630);
    const large = figureImages()[1];
    expect(result.current.revision).toBe(2);
    expect(drawFrame(result.current, [a], 400)[0]).toBe(large);

    // Zooming out returns to the thumbnail, and zooming in again asks for nothing.
    expect(drawFrame(result.current, [a], 100)[0]).toBe(small);
    expect(drawFrame(result.current, [a], 400)[0]).toBe(large);
    expect(loadCellThumbnail).toHaveBeenCalledTimes(2);

    unmount();
    expect(revokeObjectURL.mock.calls).toEqual([["blob:1"], ["blob:2"]]);
  });

  it("keeps drawing the thumbnail when its preview fails", async () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a]);
    await load("a");
    drawFrame(result.current, [a], 400);
    answers.get("a:preview")!.fail();
    await Promise.resolve();
    await Promise.resolve();

    expect(drawFrame(result.current, [a], 400)).toEqual([figureImages()[0]]);
    expect(loadCellThumbnail).toHaveBeenCalledTimes(2);
  });

  it("drops the request of a preview that is off screen or no longer needed", async () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a, b]);
    await load("a");
    await load("b");
    drawFrame(result.current, [a, b], 400);
    const [previewA, previewB] = ["a:preview", "b:preview"].map((id) => answers.get(id)!.signal);

    drawFrame(result.current, [a], 400);
    expect([previewA.aborted, previewB.aborted]).toEqual([false, true]);
    drawFrame(result.current, [a]);
    expect(previewA.aborted).toBe(true);
  });

  it("limits previews to a quarter of the cache, evicting only those off screen", async () => {
    const { result } = renderHook(() => useCanvasFigureCache(4));
    drawFrame(result.current, [a, b]);
    await load("a");
    await load("b");

    const [smallA, smallB] = figureImages();
    drawFrame(result.current, [a, b], 400);
    await load("a:preview", 840, 630);
    const largeA = figureImages()[2];
    // The card without a preview keeps its thumbnail instead of taking the other's slot.
    const drawn = drawFrame(result.current, [a, b], 400);
    expect(drawn[0]).toBe(largeA);
    expect(drawn[1]).toBe(smallB);
    expect(answers.has("b:preview")).toBe(false);

    drawFrame(result.current, [b], 400);
    expect(answers.has("b:preview")).toBe(true);
    expect(largeA.src).toBe("");
    expect(drawFrame(result.current, [a])[0]).toBe(smallA);
  });

  it("draws a thumbnail from an object URL and revokes it on unmount", async () => {
    const { result, unmount } = renderHook(() => useCanvasFigureCache());
    expect(drawFrame(result.current, [a, a])).toEqual([null, null]);
    expect(loadCellThumbnail).toHaveBeenCalledTimes(1);

    await load("a");

    expect(result.current.revision).toBe(1);
    expect(drawFrame(result.current, [a])).toEqual(figureImages());
    expect(figureImages()[0].src).toBe("blob:1");
    expect(revokeObjectURL).not.toHaveBeenCalled();
    unmount();
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:1");
  });

  it("revokes the URL of an evicted thumbnail", async () => {
    const { result } = renderHook(() => useCanvasFigureCache(1));
    drawFrame(result.current, [a]);
    await load("a");

    drawFrame(result.current, [b]);

    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:1");
  });

  it("drops requests for cells that left the screen and asks again when they return", async () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a, b]);
    await load("a");
    expect(answers.get("b")!.signal.aborted).toBe(false);

    // One frame without b is enough; no later redraw has to follow.
    drawFrame(result.current, [a, c]);
    expect(answers.get("b")!.signal.aborted).toBe(true);
    expect(answers.get("c")!.signal.aborted).toBe(false);
    // A loaded thumbnail stays for when its cell returns.
    drawFrame(result.current, [c]);
    expect(revokeObjectURL).not.toHaveBeenCalled();

    drawFrame(result.current, [a, b, c]);
    expect(loadCellThumbnail.mock.calls.map(([taskId]) => taskId)).toEqual(["a", "b", "c", "b"]);
  });

  it("drops every pending request in a frame that draws no cell", () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a, b]);

    drawFrame(result.current, []);

    expect([...answers.values()].map(({ signal }) => signal.aborted)).toEqual([true, true]);
  });

  it("never asks again for a thumbnail that failed", async () => {
    const { result } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a]);
    answers.get("a")!.fail();
    await Promise.resolve();
    await Promise.resolve();

    expect(drawFrame(result.current, [a])).toEqual([null]);
    expect(loadCellThumbnail).toHaveBeenCalledTimes(1);
  });

  it("aborts requests on unmount and creates no URL for a late answer", async () => {
    const { result, unmount } = renderHook(() => useCanvasFigureCache());
    drawFrame(result.current, [a]);

    unmount();
    await answers.get("a")!.finish();

    expect(answers.get("a")!.signal.aborted).toBe(true);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });
});
