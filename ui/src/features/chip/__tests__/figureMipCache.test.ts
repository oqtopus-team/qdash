// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { FakeFigureImage, loadedImageElement } from "@/test/chipCanvas";

import { createFigureMipCache, figureMipLevel } from "../figureMipCache";

interface HalvingStep {
  from: unknown;
  canvas: HTMLCanvasElement;
  /** The size drawn, kept here because freeing the canvas resets its own. */
  size: [number, number];
  quality: string;
}

let steps: HalvingStep[];
let hasContext: boolean;

beforeEach(() => {
  steps = [];
  hasContext = true;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function getContext(
    this: HTMLCanvasElement,
  ) {
    if (!hasContext) return null;
    const context = {
      imageSmoothingQuality: "low",
      drawImage: (from: unknown, _x: number, _y: number, width: number, height: number) => {
        const quality = context.imageSmoothingQuality;
        steps.push({ from, canvas: this, size: [width, height], quality });
      },
    };
    return context as never;
  });
});

afterEach(() => vi.restoreAllMocks());

const sizeOf = (source: CanvasImageSource) => {
  const { width, height } = source as HTMLCanvasElement;
  return [width, height];
};

describe("figureMipLevel", () => {
  it.each([
    [700, 500, 700, 500, 0],
    [700, 500, 350, 250, 0],
    [700, 500, 340, 243, 1],
    [1400, 1000, 100, 71, 3],
    // An enlarged thumbnail is drawn as it is.
    [192, 144, 800, 600, 0],
    // 88x63 is the last copy above the floor.
    [700, 500, 10, 7, 3],
  ])("reduces %ix%i drawn at %ix%i to level %i", (width, height, toWidth, toHeight, level) => {
    expect(figureMipLevel(width, height, toWidth, toHeight)).toBe(level);
  });
});

describe("createFigureMipCache", () => {
  it("halves step by step with high quality, freeing the steps in between", () => {
    const image = loadedImageElement(1400, 1000);
    const source = createFigureMipCache().select(image, 100, 71, 1);

    expect(steps.map(({ size }) => size)).toEqual([
      [700, 500],
      [350, 250],
      [175, 125],
    ]);
    expect(steps[0].from).toBe(image);
    expect(steps[1].from).toBe(steps[0].canvas);
    expect(steps[2].from).toBe(steps[1].canvas);
    expect(steps.every(({ quality }) => quality === "high")).toBe(true);
    expect(source).toBe(steps[2].canvas);
    expect(steps.map(({ canvas }) => canvas.width)).toEqual([0, 0, 175]);
  });

  it("makes a new copy only when the drawn size needs another level", () => {
    const image = loadedImageElement(1400, 1000);
    const cache = createFigureMipCache();
    const small = cache.select(image, 100, 71, 1);
    expect(cache.select(image, 120, 86, 2)).toBe(small);
    expect(steps).toHaveLength(3);

    // Zooming in starts over from the image, and zooming out continues from the held copy.
    const large = cache.select(image, 200, 143, 3);
    expect(sizeOf(small)).toEqual([0, 0]);
    expect(sizeOf(large)).toEqual([350, 250]);
    expect(steps).toHaveLength(5);
    expect(sizeOf(cache.select(image, 100, 71, 4))).toEqual([175, 125]);
    expect(steps).toHaveLength(6);
    expect(steps[5].from).toBe(large);
    expect(sizeOf(large)).toEqual([0, 0]);

    // At full size the image itself is drawn and no copy is held.
    expect(cache.select(image, 1400, 1000, 5)).toBe(image);
    expect(steps[5].canvas.width).toBe(0);
  });

  it("frees the least recently drawn copies over the budget, but none on screen", () => {
    const [a, b, c] = [1, 2, 3].map(() => loadedImageElement(400, 400));
    const cache = createFigureMipCache(200 * 200 * 2);
    const copyA = cache.select(a, 100, 100, 1);
    const copyB = cache.select(b, 100, 100, 1);
    cache.trim(1);
    cache.select(a, 100, 100, 2);
    const copyC = cache.select(c, 100, 100, 2);
    cache.trim(2);
    expect([copyA, copyB, copyC].map((copy) => sizeOf(copy)[0])).toEqual([200, 0, 200]);

    cache.select(a, 100, 100, 3);
    const nextB = cache.select(b, 100, 100, 3);
    cache.select(c, 100, 100, 3);
    cache.trim(3);
    expect([copyA, nextB, copyC].map((copy) => sizeOf(copy)[0])).toEqual([200, 200, 200]);

    cache.release(a);
    expect(sizeOf(copyA)).toEqual([0, 0]);
    cache.clear();
    expect([nextB, copyC].map((copy) => sizeOf(copy)[0])).toEqual([0, 0]);
  });

  it("draws the image itself without a 2D context or a real image element", () => {
    const cache = createFigureMipCache();
    const fake = new FakeFigureImage();
    fake.load(1400, 1000);
    expect(cache.select(fake as never, 100, 71, 1)).toBe(fake);

    hasContext = false;
    const image = loadedImageElement(1400, 1000);
    expect(cache.select(image, 100, 71, 1)).toBe(image);
    expect(steps).toHaveLength(0);
  });
});
