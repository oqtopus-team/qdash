import { act, fireEvent, screen } from "@testing-library/react";
import { expect, vi } from "vite-plus/test";

import { buildMuxGroupBoxes, buildQidToMux } from "@/lib/utils/mux-groups";

/** What one drawn frame of a canvas recorded: fills, text, and the figure images drawn. */
interface CanvasFrameRecord {
  fills: number;
  /** The fill style of each fill, in order. */
  fillStyles: string[];
  texts: string[];
  /** The `src` of each image drawn, in order. */
  images: string[];
}

const emptyFrame = (): CanvasFrameRecord => ({ fills: 0, fillStyles: [], texts: [], images: [] });

const framesByCanvas = new WeakMap<HTMLCanvasElement, CanvasFrameRecord[]>();

function createContextStub(frames: CanvasFrameRecord[]) {
  const current = () => frames[frames.length - 1] ?? emptyFrame();
  const recorded: Record<string | symbol, unknown> = {
    clearRect: () => frames.push(emptyFrame()),
    fill: () => {
      current().fills += 1;
      current().fillStyles.push(String(recorded.fillStyle));
    },
    fillText: (text: string) => {
      current().texts.push(text);
    },
    measureText: (text: string) => ({ width: text.length * 6 }),
    drawImage: (image: { src: string }) => {
      current().images.push(image.src);
    },
  };
  return new Proxy(recorded, {
    get(target, prop) {
      if (!(prop in target)) target[prop] = vi.fn();
      return target[prop];
    },
    set(target, prop, value) {
      target[prop] = value;
      return true;
    },
  });
}

/**
 * Give every canvas a recording 2D context (happy-dom has none). A frame starts at
 * `clearRect`. Returns the function that restores the original `getContext`.
 */
export function installCanvasContextStub(): () => void {
  const original = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, "getContext");
  Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
    configurable: true,
    value: function getContext(this: HTMLCanvasElement) {
      let frames = framesByCanvas.get(this);
      if (!frames) {
        frames = [];
        framesByCanvas.set(this, frames);
      }
      return createContextStub(frames);
    },
  });
  return () => {
    if (original) Object.defineProperty(HTMLCanvasElement.prototype, "getContext", original);
  };
}

/** The last frame drawn on the canvas with `testId`, by default the pan/zoom chip canvas. */
export function lastCanvasFrame(testId = "chip-canvas"): CanvasFrameRecord {
  const frames = framesByCanvas.get(screen.getByTestId(testId)) ?? [];
  const frame = frames[frames.length - 1];
  expect(frame).toBeDefined();
  return frame;
}

/** Submit a query to the canvas toolbar's jump-to search box named `label`. */
export function canvasJumpTo(label: string, query: string): void {
  const input = screen.getByRole("searchbox", { name: label });
  fireEvent.change(input, { target: { value: query } });
  fireEvent.submit(input.closest("form")!);
}

/**
 * `useTopologyConfig` result of a square chip numbered row-major, with 2x2 MUXes and
 * nearest-neighbor couplings (right and down) in topology order.
 */
export function squareChipTopology(size: number) {
  const qubits: Record<number, { row: number; col: number }> = {};
  const muxes: Record<string, number[]> = {};
  const couplings: [number, number][] = [];
  for (let qid = 0; qid < size * size; qid++) {
    const row = Math.floor(qid / size);
    const col = qid % size;
    qubits[qid] = { row, col };
    (muxes[Math.floor(row / 2) * (size / 2) + Math.floor(col / 2)] ??= []).push(qid);
    if (col + 1 < size) couplings.push([qid, qid + 1]);
    if (row + 1 < size) couplings.push([qid, qid + size]);
  }
  const muxGroups = buildMuxGroupBoxes(muxes, qubits);
  return {
    muxSize: 2,
    hasMux: true,
    layoutType: "grid",
    showMuxBoundaries: true,
    qubits,
    couplings,
    gridSize: size,
    muxGroups,
    qidToMux: buildQidToMux(muxGroups),
  };
}

/**
 * Assert the screen-reader-only text around a canvas (`application`) is anchored inside the
 * canvas's own positioned root. Absolutely positioned `sr-only` text with no positioned
 * ancestor is placed against <html> and grows the page past the app shell.
 */
export function expectSrOnlyAnchoredToCanvas(canvas: HTMLElement): void {
  const root = canvas.parentElement?.closest<HTMLElement>(".relative");
  expect(root).toBeTruthy();
  const srOnly = [...root!.querySelectorAll<HTMLElement>(".sr-only")].filter(
    (element) => !canvas.contains(element),
  );
  expect(srOnly.length).toBeGreaterThanOrEqual(2);
  for (const element of srOnly) {
    expect(element.classList.contains("top-0") && element.classList.contains("left-0")).toBe(true);
    expect(element.parentElement?.closest(".relative")).toBe(root);
  }
}

/**
 * Stand-in for the figure images a canvas loads: happy-dom never loads images, so a test
 * finishes each one with `load()` or `fail()`.
 */
export class FakeFigureImage {
  src = "";
  decoding = "";
  complete = false;
  naturalWidth = 0;
  naturalHeight = 0;
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor() {
    createdImages.push(this);
  }

  removeAttribute(name: string): void {
    if (name === "src") this.src = "";
  }

  load(width = 400, height = 300): void {
    this.complete = true;
    this.naturalWidth = width;
    this.naturalHeight = height;
    this.onload?.();
  }

  fail(): void {
    this.complete = true;
    this.onerror?.();
  }
}

/** A real `<img>` reporting a loaded picture of the given size, which happy-dom never loads. */
export function loadedImageElement(width: number, height: number): HTMLImageElement {
  const image = document.createElement("img");
  Object.defineProperties(image, {
    complete: { value: true },
    naturalWidth: { value: width },
    naturalHeight: { value: height },
  });
  return image;
}

let createdImages: FakeFigureImage[] = [];
let pendingFrames = new Map<number, FrameRequestCallback>();
let nextFrameId = 1;

/**
 * Replace `Image` with `FakeFigureImage` and queue animation frames until `flushFrames()`.
 * Returns the function that restores both globals.
 */
export function installFigureImageStub(): () => void {
  createdImages = [];
  pendingFrames = new Map();
  vi.stubGlobal("Image", FakeFigureImage);
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    const id = nextFrameId++;
    pendingFrames.set(id, callback);
    return id;
  });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => pendingFrames.delete(id));
  return () => vi.unstubAllGlobals();
}

/** The figure images created since `installFigureImageStub`, in creation order. */
export function figureImages(): FakeFigureImage[] {
  return createdImages;
}

/** The number of animation frames queued and not yet run. */
export function pendingFrameCount(): number {
  return pendingFrames.size;
}

/** Run the queued animation frames inside `act`, as the browser would on its next frame. */
export function flushFrames(): void {
  const callbacks = [...pendingFrames.values()];
  pendingFrames.clear();
  act(() => callbacks.forEach((callback) => callback(performance.now())));
}

/** Finish loading every figure image created so far, then run the redraw frame. */
export function loadAllFigures(): void {
  createdImages.forEach((image) => {
    if (!image.complete) image.load();
  });
  flushFrames();
}
