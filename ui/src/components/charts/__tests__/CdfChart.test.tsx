import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { CdfChart, type CdfSeries } from "@/components/charts/CdfChart";
import { chartTheme } from "@/lib/chartTheme";
import { expectNoA11yViolations } from "@/test/a11y";
import { stubCanvas2d } from "@/test/canvas2d";

const theme = vi.hoisted(() => ({ isDark: false }));
vi.mock("@/contexts/ThemeContext", () => ({ useIsDarkTheme: () => theme.isDark }));

const t1: CdfSeries = {
  id: "t1",
  label: "T1",
  cdf: { x: [0, 10, 20, 30], y: [0, 50, 100, 100], median: 20, n: 2 },
  colorIndex: 0,
};
const t2: CdfSeries = {
  id: "t2",
  label: "T2",
  cdf: { x: [5, 15, 25], y: [0, 100, 100], median: 15, n: 1 },
  colorIndex: 1,
};
const SINGLE = [t1];
const GROUPED = [t1, t2];

let resize: () => void;
const disconnect = vi.fn();

function plotRoot(container: HTMLElement) {
  return container.querySelector<HTMLElement>(".uplot");
}

/** The plot area with a layout box at the page origin, so `clientX` is a plot position. */
function plotArea(container: HTMLElement) {
  const over = container.querySelector<HTMLElement>(".u-over");
  if (!over) throw new Error("uPlot did not render its plot area");
  const width = Number.parseFloat(over.style.width);
  const height = Number.parseFloat(over.style.height);
  vi.spyOn(over, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, width, height));
  fireEvent(window, new Event("resize"));
  return { over, width, height, left: Number.parseFloat(over.style.left) };
}

/** Moves the pointer to a fraction of the plot area's width. */
function hover(container: HTMLElement, fraction: number) {
  const { over, width } = plotArea(container);
  fireEvent.mouseEnter(over, { clientX: width * fraction, clientY: 20 });
  fireEvent.mouseMove(over, { clientX: width * fraction, clientY: 20 });
}

/** Presses the button and drags across a range of the plot area without releasing it. */
function startDrag(container: HTMLElement, from: number, to: number) {
  const { over, width } = plotArea(container);
  fireEvent.mouseMove(over, { clientX: width * from, clientY: 20 });
  fireEvent.mouseDown(over, { button: 0, clientX: width * from, clientY: 20 });
  // uPlot ignores a drag move that reports no movement.
  fireEvent.mouseMove(over, { clientX: width * to, clientY: 20, movementX: width * (to - from) });
  return { clientX: width * to, clientY: 20 };
}

/** Records the `mouseup` listeners that are on `document` now. */
function trackDocumentMouseup() {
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
function stubTooltipSize(width: number, height: number) {
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(width);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(200);
}

function tooltipBox() {
  const { left, top } = screen.getByTestId("cdf-tooltip").style;
  return { left: Number.parseFloat(left), top: Number.parseFloat(top) };
}

/** Counts the dotted median lines drawn since the mock was last cleared. */
function medianCount({ setLineDash }: ReturnType<typeof stubCanvas2d>["context"]) {
  return setLineDash.mock.calls.filter(([segments]) => segments[0] === 3 * devicePixelRatio).length;
}

const legendButton = (name: RegExp) => screen.getByRole("button", { name });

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

async function renderChart(props: Partial<React.ComponentProps<typeof CdfChart>> = {}) {
  const view = render(
    <CdfChart series={SINGLE} title="T1" unit="μs" height={200} showLegend {...props} />,
  );
  // uPlot commits its first draw in a microtask.
  await act(async () => {});
  return view;
}

describe("CdfChart", () => {
  beforeEach(() => {
    theme.isDark = false;
    disconnect.mockClear();
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: () => void) {
          resize = callback;
        }
        observe() {}
        disconnect = disconnect;
      },
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("keeps the summary and legend when the canvas has no 2D context", async () => {
    const { container } = await renderChart({ series: GROUPED });

    expect(plotRoot(container)).toBeNull();
    expect(
      screen.getByRole("img", {
        name: "CDF chart. T1: n=2, median 20.00 μs; T2: n=1, median 15.00 μs",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("T1 (n=2)")).toBeInTheDocument();
    expect(screen.getByText("T1 Median: 20.00")).toBeInTheDocument();
    expect(screen.getByText("T2 Median: 15.00")).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("labels a single median without the series name and hides the legend on request", async () => {
    const { rerender } = await renderChart();
    expect(screen.getByText("Median: 20.00")).toBeInTheDocument();

    rerender(<CdfChart series={SINGLE} title="T1" unit="μs" height={200} />);
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("draws a dotted median from 0% to 50% for each series", async () => {
    const { context } = stubCanvas2d(500);
    const { container } = await renderChart({ series: GROUPED });

    expect(medianCount(context)).toBe(2);

    const over = container.querySelector<HTMLElement>(".u-over");
    const plotHeight = Number.parseFloat(over?.style.height ?? "") * devicePixelRatio;
    const lastMove = context.moveTo.mock.lastCall;
    const lastLine = context.lineTo.mock.lastCall;
    expect(lastLine?.[0]).toBe(lastMove?.[0]);
    expect(lastMove?.[1] - lastLine?.[1]).toBeCloseTo(plotHeight / 2, 0);
  });

  it("shows every series' percentage at the hovered value and clears on leave", async () => {
    stubCanvas2d(500);
    const { container } = await renderChart({ series: GROUPED });

    // x spans 0 to 30, so 0.52 is 15.6: T1 holds 50% and T2 has reached 100%.
    act(() => hover(container, 0.52));

    const tooltip = screen.getByTestId("cdf-tooltip");
    expect(tooltip).toHaveTextContent("15.600 μs");
    expect(tooltip).toHaveTextContent("Cumulative %");
    expect(tooltip).toHaveTextContent("T150.0%");
    expect(tooltip).toHaveTextContent("T2100.0%");
    await expectNoA11yViolations();

    const over = container.querySelector(".u-over");
    act(() => {
      if (over) fireEvent.mouseLeave(over);
    });
    expect(screen.queryByTestId("cdf-tooltip")).not.toBeInTheDocument();
  });

  it("holds the previous level between steps instead of reading the nearest one", async () => {
    stubCanvas2d(500);
    const { container } = await renderChart();

    // 0.26 of 0 to 30 is 7.8, which is nearer to the step at 10 but still before it.
    act(() => hover(container, 0.26));
    expect(screen.getByTestId("cdf-tooltip")).toHaveTextContent(/7\.800 μs.*T10\.0%/);

    act(() => hover(container, 0.6));
    expect(screen.getByTestId("cdf-tooltip")).toHaveTextContent(/18\.000 μs.*T150\.0%/);
  });

  it("keeps the readout in place when zoomed between two observations", async () => {
    stubCanvas2d(500);
    stubTooltipSize(120, 40);
    const { container } = await renderChart();

    // Zoom to 12 to 18, which holds no vertex of 0, 10, 20 and 30.
    await act(async () => {
      const end = startDrag(container, 0.4, 0.6);
      fireEvent.mouseUp(document, { button: 0, ...end });
    });

    for (const { fraction, value } of [
      { fraction: 0.02, value: "12.120 μs" },
      { fraction: 0.5, value: "15.000 μs" },
      { fraction: 0.98, value: "17.880 μs" },
    ]) {
      act(() => hover(container, fraction));
      const tooltip = screen.getByTestId("cdf-tooltip");
      expect(tooltip).toHaveTextContent(value);
      expect(tooltip).toHaveTextContent("T150.0%");
      expect(tooltipBox().left).toBeGreaterThanOrEqual(0);
      expect(tooltipBox().left + 120).toBeLessThanOrEqual(500);
    }
  });

  it("clamps a wide, tall tooltip inside a narrow chart", async () => {
    stubCanvas2d(320);
    const { container } = await renderChart({ series: GROUPED });

    stubTooltipSize(300, 196);
    act(() => hover(container, 0.1));
    expect(tooltipBox()).toEqual({ left: 0, top: 4 });

    stubTooltipSize(100, 40);
    act(() => hover(container, 0.1));
    const { left, width } = plotArea(container);
    expect(tooltipBox().left).toBeCloseTo(left + width * 0.1 + 8);
    expect(tooltipBox().top).toBe(8);

    act(() => hover(container, 0.95));
    expect(tooltipBox().left).toBeCloseTo(left + width * 0.95 - 8 - 100);
  });

  it.each(["unmount", "rebuild"])("drops the document drag listener on %s", async (teardown) => {
    stubCanvas2d(500);
    const active = trackDocumentMouseup();
    const { container, rerender, unmount } = await renderChart();
    const before = new Set(active);

    act(() => {
      startDrag(container, 0.2, 0.4);
    });
    expect(active.size).toBe(before.size + 1);

    if (teardown === "unmount") unmount();
    else rerender(<CdfChart series={[t1]} title="T1" unit="μs" height={200} showLegend />);

    expect(active).toEqual(before);
  });

  it("releases the drag listener after a completed drag and after a repeated press", async () => {
    stubCanvas2d(500);
    const active = trackDocumentMouseup();
    const { container } = await renderChart();
    const before = active.size;

    await act(async () => {
      startDrag(container, 0.2, 0.4);
      const end = startDrag(container, 0.3, 0.6);
      expect(active.size).toBe(before + 1);
      fireEvent.mouseUp(document, { button: 0, ...end });
    });

    expect(active.size).toBe(before);
  });

  it("toggles a series in the legend, tooltip, medians, and summary", async () => {
    const { context } = stubCanvas2d(500);
    const { container } = await renderChart({ series: GROUPED });
    act(() => hover(container, 0.52));
    const button = legendButton(/^T1 /);
    expect(button).toHaveAttribute("aria-pressed", "true");

    context.setLineDash.mockClear();
    await act(async () => {
      fireEvent.click(button);
    });

    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(legendButton(/^T2 /)).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("cdf-tooltip")).not.toHaveTextContent("T1");
    expect(screen.getByTestId("cdf-tooltip")).toHaveTextContent("T2100.0%");
    expect(screen.getByRole("img")).toHaveAccessibleName("CDF chart. T2: n=1, median 15.00 μs");
    expect(medianCount(context)).toBe(1);
    await expectNoA11yViolations();

    context.setLineDash.mockClear();
    await act(async () => {
      fireEvent.click(button);
    });
    expect(button).toHaveAttribute("aria-pressed", "true");
    expect(medianCount(context)).toBe(2);
  });

  it("isolates a series on double click and restores all on the next one", async () => {
    stubCanvas2d(500);
    await renderChart({ series: [...GROUPED, { ...t2, id: "t3", label: "T3" }] });
    const pressed = () =>
      screen.getAllByRole("button").map((button) => button.getAttribute("aria-pressed"));
    const doubleClick = (button: HTMLElement) => {
      fireEvent.click(button);
      fireEvent.click(button);
      fireEvent.doubleClick(button);
    };

    doubleClick(legendButton(/^T2 /));
    expect(pressed()).toEqual(["false", "true", "false"]);
    await expectNoA11yViolations();

    doubleClick(legendButton(/^T3 /));
    expect(pressed()).toEqual(["false", "false", "true"]);

    doubleClick(legendButton(/^T3 /));
    expect(pressed()).toEqual(["true", "true", "true"]);
  });

  it("keeps a hidden series hidden when the data or theme rebuilds the chart", async () => {
    const { context } = stubCanvas2d(500);
    const { rerender } = await renderChart({ series: GROUPED });
    await act(async () => {
      fireEvent.click(legendButton(/^T1 /));
    });

    context.setLineDash.mockClear();
    theme.isDark = true;
    rerender(<CdfChart series={[t1, t2]} title="T1" unit="μs" height={200} showLegend />);
    await act(async () => {});

    expect(legendButton(/^T1 /)).toHaveAttribute("aria-pressed", "false");
    expect(medianCount(context)).toBe(1);
  });

  it("says so when every series is hidden", async () => {
    stubCanvas2d(500);
    const { container } = await renderChart();
    await act(async () => {
      fireEvent.click(legendButton(/^T1 /));
    });
    act(() => hover(container, 0.5));

    expect(screen.queryByTestId("cdf-tooltip")).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "CDF chart. All series hidden" })).toBeInTheDocument();
  });

  it("keeps secondary text at 4.5:1 or more in both themes", async () => {
    stubCanvas2d(500);
    const { container } = await renderChart({ series: GROUPED });
    act(() => hover(container, 0.5));

    for (const element of [screen.getByText("Cumulative %"), legendButton(/^T1 /)]) {
      const alpha = Number(/text-base-content\/(\d+)/.exec(element.className)?.[1]) / 100;
      // base-content on base-100 of each theme in globals.css; dark text has its own 0.87 alpha.
      expect(contrast([60, 60, 67], alpha, [255, 255, 255])).toBeGreaterThanOrEqual(4.5);
      expect(contrast([255, 255, 255], 0.87 * alpha, [27, 27, 31])).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("follows the container width", async () => {
    const { layout } = stubCanvas2d(500);
    const { container } = await renderChart();
    expect(container.querySelector(".u-wrap")).toHaveStyle({ width: "500px" });

    layout.width = 900;
    await act(async () => resize());
    expect(container.querySelector(".u-wrap")).toHaveStyle({ width: "900px" });

    // A hidden container reports no width; the last size stays.
    layout.width = 0;
    await act(async () => resize());
    expect(container.querySelector(".u-wrap")).toHaveStyle({ width: "900px" });
  });

  it("clears the hover readout on resize until the pointer moves again", async () => {
    const { layout } = stubCanvas2d(900);
    const { container } = await renderChart();
    const dots = () => container.querySelectorAll("span.rounded-full");
    act(() => hover(container, 0.9));
    expect(screen.getByTestId("cdf-tooltip")).toBeInTheDocument();
    expect(dots()).toHaveLength(1);

    layout.width = 320;
    await act(async () => resize());
    expect(screen.queryByTestId("cdf-tooltip")).not.toBeInTheDocument();
    expect(dots()).toHaveLength(0);

    act(() => hover(container, 0.9));
    expect(screen.getByTestId("cdf-tooltip")).toHaveTextContent("27.000 μs");
    expect(Number.parseFloat((dots()[0] as HTMLElement).style.left)).toBeLessThanOrEqual(320);
  });

  it("redraws in the dark palette without leaving the old canvas behind", async () => {
    stubCanvas2d(500);
    const { container, rerender } = await renderChart();
    const swatch = () => screen.getByText("T1 (n=2)").previousElementSibling;
    expect(swatch()).toHaveStyle({ borderColor: chartTheme(false).series[0] });

    theme.isDark = true;
    rerender(<CdfChart series={[t1]} title="T1" unit="μs" height={200} showLegend />);
    await act(async () => {});

    expect(swatch()).toHaveStyle({ borderColor: chartTheme(true).series[0] });
    expect(container.querySelectorAll(".uplot")).toHaveLength(1);
  });

  it("destroys the canvas and disconnects the observer on unmount", async () => {
    stubCanvas2d(500);
    const { container, unmount } = await renderChart();
    const root = plotRoot(container);
    expect(root?.isConnected).toBe(true);

    unmount();

    expect(root?.parentElement).toBeNull();
    expect(disconnect).toHaveBeenCalledOnce();
  });
});
