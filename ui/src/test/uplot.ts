import { fireEvent } from "@testing-library/react";
import { expect, vi } from "vite-plus/test";

/** The plot area with a layout box at the page origin, so `clientX` is a plot position. */
export function plotArea(container: HTMLElement) {
  const over = container.querySelector<HTMLElement>(".u-over");
  if (!over) throw new Error("uPlot did not render its plot area");
  const width = Number.parseFloat(over.style.width);
  const height = Number.parseFloat(over.style.height);
  vi.spyOn(over, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, width, height));
  fireEvent(window, new Event("resize"));
  return { over, width, height, left: Number.parseFloat(over.style.left) };
}

/** Moves the pointer to a fraction of the plot area's width. */
export function hover(container: HTMLElement, fraction: number) {
  const { over, width } = plotArea(container);
  fireEvent.mouseEnter(over, { clientX: width * fraction, clientY: 20 });
  fireEvent.mouseMove(over, { clientX: width * fraction, clientY: 20 });
}

/** Presses the button and drags across a range of the plot area without releasing it. */
export function startDrag(container: HTMLElement, from: number, to: number) {
  const { over, width } = plotArea(container);
  fireEvent.mouseMove(over, { clientX: width * from, clientY: 20 });
  fireEvent.mouseDown(over, { button: 0, clientX: width * from, clientY: 20 });
  // uPlot ignores a drag move that reports no movement.
  fireEvent.mouseMove(over, { clientX: width * to, clientY: 20, movementX: width * (to - from) });
  return { clientX: width * to, clientY: 20 };
}

/** Records the `mouseup` listeners that are on `document` now. */
export function trackDocumentMouseup() {
  const active = new Set<unknown>();
  const { addEventListener, removeEventListener } = document;
  vi.spyOn(document, "addEventListener").mockImplementation(
    (...args: Parameters<Document["addEventListener"]>) => {
      if (args[0] === "mouseup") active.add(args[1]);
      addEventListener.apply(document, args);
    },
  );
  vi.spyOn(document, "removeEventListener").mockImplementation(
    (...args: Parameters<Document["removeEventListener"]>) => {
      if (args[0] === "mouseup") active.delete(args[1]);
      removeEventListener.apply(document, args);
    },
  );
  return active;
}

/** Gives the tooltip a measured size; the chart reports `clientWidth` and `clientHeight`. */
export function stubTooltipSize(width: number, height: number) {
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(width);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(200);
}

/** Relative luminance contrast of `text` at `alpha` over `surface`, all channels 0 to 255. */
function contrast(text: number[], alpha: number, surface: number[]) {
  const luminance = (rgb: number[]) => {
    const [r, g, b] = rgb.map((channel) => {
      const c = channel / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const blended = text.map((channel, i) => channel * alpha + surface[i] * (1 - alpha));
  const [dark, light] = [luminance(blended), luminance(surface)].sort((a, b) => a - b);
  return (light + 0.05) / (dark + 0.05);
}

/** Asserts 4.5:1 for a `text-base-content/<alpha>` element in the light and dark themes. */
export function expectReadableText(element: Element) {
  const alpha = Number(/text-base-content\/(\d+)/.exec(element.className)?.[1]) / 100;
  // base-content on base-100 of each theme in globals.css; dark text has its own 0.87 alpha.
  expect(contrast([60, 60, 67], alpha, [255, 255, 255])).toBeGreaterThanOrEqual(4.5);
  expect(contrast([255, 255, 255], 0.87 * alpha, [27, 27, 31])).toBeGreaterThanOrEqual(4.5);
}
