// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { prepareHiDpiCanvas } from "@/components/canvas/chipCanvasDraw";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";
import { loadedImageElement } from "@/test/chipCanvas";

import { drawFigureCard, loadedTaskFigure } from "../taskCanvasDraw";

const colors = { base300: "#ccc" } as CanvasThemeColors;
const rect = { x: 10.3, y: 20.7, width: 61.7, height: 61.7, radius: 4 };

function createContext(getTransform?: () => unknown) {
  const methods =
    "beginPath moveTo lineTo arcTo closePath fill stroke save restore clip setTransform clearRect";
  const context = {
    ...Object.fromEntries(methods.split(" ").map((name) => [name, vi.fn()])),
    imageSmoothingEnabled: false,
    imageSmoothingQuality: "low",
    drawImage: vi.fn(),
    getTransform,
  };
  return { context, ctx: context as never as CanvasRenderingContext2D };
}

afterEach(() => vi.restoreAllMocks());

describe("prepareHiDpiCanvas", () => {
  it("smooths images with high quality", () => {
    const { context, ctx } = createContext();
    const canvas = document.createElement("canvas");
    vi.spyOn(canvas, "getContext").mockReturnValue(ctx as never);

    expect(prepareHiDpiCanvas(canvas, 100, 100)).toBe(ctx);
    expect(context.imageSmoothingEnabled).toBe(true);
    expect(context.imageSmoothingQuality).toBe("high");
  });
});

describe("drawFigureCard", () => {
  it.each([1, 1.5, 2])("draws on whole device pixels with high quality at %fx", (dpr) => {
    const { context, ctx } = createContext(() => ({ a: dpr }));
    drawFigureCard(ctx, loadedImageElement(700, 500), rect, colors);

    expect(context.imageSmoothingEnabled).toBe(true);
    expect(context.imageSmoothingQuality).toBe("high");
    const [, ...box] = context.drawImage.mock.calls[0] as [unknown, ...number[]];
    expect(box).toHaveLength(4);
    for (const value of box) {
      expect(value * dpr).toBeCloseTo(Math.round(value * dpr), 6);
    }
    expect(box[2] / box[3]).toBeCloseTo(1.4, 1);
  });

  it.each([undefined, () => undefined, () => ({ a: 0 }), () => ({ a: Number.NaN })])(
    "assumes one device pixel per unit when the context reports no scale (%#)",
    (getTransform) => {
      const { context, ctx } = createContext(getTransform);
      const image = loadedImageElement(700, 500);
      drawFigureCard(ctx, image, rect, colors);
      expect(context.drawImage).toHaveBeenCalledExactlyOnceWith(image, 12, 31, 59, 42);
    },
  );

  it("draws the source chosen for the figure's size in device pixels", () => {
    const { context, ctx } = createContext(() => ({ a: 2 }));
    const image = loadedImageElement(700, 500);
    const scaled = document.createElement("canvas");
    const getScaledSource = vi.fn(() => scaled);
    drawFigureCard(ctx, image, rect, colors, { getScaledSource });

    expect(getScaledSource).toHaveBeenCalledExactlyOnceWith(image, 118, 85);
    expect(context.drawImage.mock.calls[0][0]).toBe(scaled);
  });
});

describe("loadedTaskFigure", () => {
  it("asks for the figure at the card's size in device pixels, and for none on a tiny card", () => {
    const { ctx } = createContext(() => ({ a: 2 }));
    const task = { status: "completed", figure_path: ["/fig/a.png"] } as ChipTaskRow;
    const getImage = vi.fn(() => null);
    const figures = { beginFrame: vi.fn(), endFrame: vi.fn(), getScaledSource: vi.fn(), getImage };

    loadedTaskFigure(ctx, task, 30, 15, figures);
    expect(getImage).not.toHaveBeenCalled();
    loadedTaskFigure(ctx, task, 120, 90, figures);
    expect(getImage).toHaveBeenCalledExactlyOnceWith(expect.anything(), 240, 180);
  });
});
