import { describe, expect, it, vi } from "vite-plus/test";

import type { ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import type { ChipCanvasLayout } from "@/hooks/useChipCanvasLayout";

import { drawCouplingTaskFrame } from "../couplingTaskCanvasDraw";
import { drawQubitTaskFrame } from "../qubitTaskCanvasDraw";

const layout = {
  rows: 1,
  cols: 2,
  qidAt: ["7", "8"],
  muxGroups: [],
  showMux: false,
} as Partial<ChipCanvasLayout> as ChipCanvasLayout;

/** A frame of two 100px cells whose context records the text it draws. */
function createFrame() {
  const texts: string[] = [];
  const methods =
    "beginPath moveTo lineTo arcTo closePath fill stroke save restore clip arc drawImage";
  const ctx = {
    ...Object.fromEntries(methods.split(" ").map((name) => [name, vi.fn()])),
    fillText: (text: string) => texts.push(text),
    measureText: (text: string) => ({ width: text.length * 6 }),
  } as never as CanvasRenderingContext2D;
  const frame: ChipCanvasFrame = {
    ctx,
    transform: { scale: 1, offsetX: 0, offsetY: 0 },
    viewport: { width: 210, height: 100 },
    visible: { rowStart: 0, rowEnd: 0, colStart: 0, colEnd: 1 },
    lod: "detail",
    cellPx: 100,
    colors: {} as ChipCanvasFrame["colors"],
    cellOrigin: (row, col) => ({ x: col * 110, y: row * 110 }),
  };
  return { frame, texts };
}

const image = { naturalWidth: 400, naturalHeight: 300 } as HTMLImageElement;
const figures = {
  beginFrame: vi.fn(),
  endFrame: vi.fn(),
  getImage: () => image,
  getScaledSource: () => image,
};
const task = { status: "failed", figure_path: ["/figures/a.png"] };

describe.each([
  ["status tiles", undefined],
  ["figure cards", figures],
])("task counts on %s", (_, source) => {
  it("counts a qubit's tasks only when it has more than one", () => {
    const { frame, texts } = createFrame();
    drawQubitTaskFrame(frame, {
      layout,
      taskOf: () => task,
      countOf: (qid) => (qid === "7" ? 3 : 1),
      figures: source,
    });

    expect(texts).toEqual(expect.arrayContaining(["7", "8", "3"]));
    expect(texts).not.toContain("1");
  });

  it("counts a coupling's tasks and labels it with the caller's text", () => {
    const { frame, texts } = createFrame();
    drawCouplingTaskFrame(frame, {
      layout,
      couplings: [{ id: "7-8", source: 7, target: 8, row: 0, col: 0.5 }],
      taskOf: () => task,
      labelOf: (coupling) => coupling.id,
      countOf: () => 3,
      figures: source,
    });

    expect(texts).toEqual(expect.arrayContaining(["7-8", "3"]));
  });

  it("shows no count and the direction by default", () => {
    const { frame, texts } = createFrame();
    drawCouplingTaskFrame(frame, {
      layout,
      couplings: [{ id: "7-8", source: 7, target: 8, row: 0, col: 0.5 }],
      taskOf: () => task,
      figures: source,
    });

    expect(texts).toContain("7→8");
    expect(texts).not.toContain("1");
  });
});

describe("figure cache capacity fallback", () => {
  it("skips qubit figures for the whole frame when visible figures exceed maxEntries", () => {
    const { frame } = createFrame();
    const getImage = vi.fn(() => image);
    const source = {
      beginFrame: vi.fn(),
      endFrame: vi.fn(),
      getImage,
      getScaledSource: () => image,
      maxEntries: 1,
    };

    drawQubitTaskFrame(frame, {
      layout,
      taskOf: () => task,
      figures: source,
    });

    expect(source.beginFrame).toHaveBeenCalledOnce();
    expect(source.endFrame).toHaveBeenCalledOnce();
    expect(getImage).not.toHaveBeenCalled();
  });

  it("draws qubit figures when visible figures fit within maxEntries", () => {
    const { frame } = createFrame();
    const getImage = vi.fn(() => image);
    const source = {
      beginFrame: vi.fn(),
      endFrame: vi.fn(),
      getImage,
      getScaledSource: () => image,
      maxEntries: 2,
    };

    drawQubitTaskFrame(frame, {
      layout,
      taskOf: () => task,
      figures: source,
    });

    expect(getImage).toHaveBeenCalledTimes(2);
  });

  it("skips coupling figures for the whole frame when visible figures exceed maxEntries", () => {
    const { frame } = createFrame();
    const getImage = vi.fn(() => image);
    const source = {
      beginFrame: vi.fn(),
      endFrame: vi.fn(),
      getImage,
      getScaledSource: () => image,
      maxEntries: 1,
    };

    drawCouplingTaskFrame(frame, {
      layout,
      couplings: [
        { id: "7-8", source: 7, target: 8, row: 0, col: 0.5 },
        { id: "8-7", source: 8, target: 7, row: 0, col: 0.5 },
      ],
      taskOf: () => task,
      figures: source,
    });

    expect(source.beginFrame).toHaveBeenCalledOnce();
    expect(source.endFrame).toHaveBeenCalledOnce();
    expect(getImage).not.toHaveBeenCalled();
  });
});
