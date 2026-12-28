import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { TimeSeries } from "@/components/charts/timeSeries";
import { TimeSeriesChart } from "@/components/charts/TimeSeriesChart";
import { chartTheme } from "@/lib/chartTheme";
import { expectNoA11yViolations } from "@/test/a11y";
import { stubCanvas2d } from "@/test/canvas2d";
import {
  expectReadableText,
  hover,
  startDrag,
  stubTooltipSize,
  trackDocumentMouseup,
} from "@/test/uplot";

const theme = vi.hoisted(() => ({ isDark: false }));
vi.mock("@/contexts/ThemeContext", () => ({ useIsDarkTheme: () => theme.isDark }));

const T0 = Date.parse("2026-01-01T00:00:00Z");
const HOUR = 3_600_000;

type Point = [hours: number, value: number, error?: number];
const points = (...list: Point[]) =>
  list.map(([hours, value, error]) => ({ timestampMs: T0 + hours * HOUR, value, error }));

const q0: TimeSeries = {
  id: "primary:0",
  label: "T1 Q0",
  color: "#111111",
  axis: "primary",
  unit: "μs",
  points: points([0, 40, 2], [5, 0], [10, 60]),
};
const q1: TimeSeries = {
  ...q0,
  id: "primary:1",
  label: "T1 Q1",
  color: "#222222",
  points: points([0, 30], [10, 20, 1]),
};
const echo: TimeSeries = {
  ...q0,
  id: "secondary:0",
  label: "T2 echo Q0",
  axis: "secondary",
  unit: "ns",
  points: points([0, 1000, 50], [10, 3000]),
};
const SINGLE = [q0];
const GROUPED = [q0, q1];
const DUAL = [q0, echo];

let resize: () => void;
const disconnect = vi.fn();

type Context = ReturnType<typeof stubCanvas2d>["context"];

const TICK_TEXT = /^-?[\d.]+(e-?\d+)?$/;
/** Numeric tick labels drawn since the mock was last cleared. */
const valueTicks = ({ fillText }: Context) =>
  fillText.mock.calls.map(([text]) => String(text)).filter((text) => TICK_TEXT.test(text));
const drawnTexts = ({ fillText }: Context) => fillText.mock.calls.map(([text]) => String(text));
/** Centers of the error bar caps, the only horizontal lines 6 px wide. */
const errorCaps = ({ moveTo, lineTo }: Context) =>
  lineTo.mock.calls.flatMap(([x, y]) =>
    moveTo.mock.calls.some(
      ([fromX, fromY]) => fromY === y && Math.abs(x - fromX - 6 * devicePixelRatio) < 1e-6,
    )
      ? [{ x: x - 3 * devicePixelRatio, y }]
      : [],
  );

const legendButton = (name: RegExp) => screen.getByRole("button", { name });
const resetButton = () => screen.queryByRole("button", { name: "Reset zoom" });
const tooltip = () => screen.getByTestId("time-series-tooltip");
const hoverMarkers = () => screen.queryAllByTestId("time-series-hover-marker");
const chartName = () => screen.getByRole("img").getAttribute("aria-label");

const chart = (props: Partial<React.ComponentProps<typeof TimeSeriesChart>> = {}) => (
  <TimeSeriesChart
    series={SINGLE}
    title="T1 Time Series"
    primaryLabel="T1 [μs]"
    secondaryLabel="T2 echo [ns]"
    showLegend
    {...props}
  />
);

async function renderChart(props: Partial<React.ComponentProps<typeof TimeSeriesChart>> = {}) {
  const view = render(chart(props));
  // uPlot commits its first draw in a microtask.
  await act(async () => {});
  return view;
}

async function zoom(container: HTMLElement, from: number, to: number) {
  await act(async () => {
    const end = startDrag(container, from, to);
    fireEvent.mouseUp(document, { button: 0, ...end });
  });
}

describe("TimeSeriesChart", () => {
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
    const { container } = await renderChart({ series: DUAL });

    expect(container.querySelector(".uplot")).toBeNull();
    expect(chartName()).toBe(
      "T1 Time Series. 2 of 2 series shown, 5 points from 2026-01-01 09:00:00 to 2026-01-01 19:00:00",
    );
    expect(legendButton(/^T2 echo Q0$/)).toHaveAttribute("aria-pressed", "true");
    await expectNoA11yViolations();
  });

  it("draws one value axis, circles, and an error bar only where the error is above zero", async () => {
    const { context } = stubCanvas2d(600, 400);
    await renderChart();

    expect(drawnTexts(context)).toContain("T1 [μs]");
    expect(drawnTexts(context)).toContain("Time (JST)");
    expect(drawnTexts(context)).not.toContain("T2 echo [ns]");
    expect(context.arc).toHaveBeenCalledTimes(3);
    expect(context.closePath).not.toHaveBeenCalled();
    // Only the first point has an error above zero.
    const [top, bottom, ...others] = errorCaps(context);
    expect(others).toEqual([]);
    const [x, y] = context.arc.mock.calls[0];
    expect([top.x, bottom.x]).toEqual([expect.closeTo(x), expect.closeTo(x)]);
    expect(top.y).toBeLessThan(y);
    expect((top.y + bottom.y) / 2).toBeCloseTo(y);
  });

  it("fits the error bars of both axes inside the plot area", async () => {
    const { context } = stubCanvas2d(600, 400);
    // Both bars reach far past the values, which alone span 0 to 60 and 1000 to 3000.
    const { container } = await renderChart({
      series: [
        { ...q0, points: points([0, 40, 90], [5, 0], [10, 60]) },
        { ...echo, points: points([2, 1000, 5000], [10, 3000]) },
      ],
    });

    expect(drawnTexts(context)).toContain("T2 echo [ns]");
    expect(context.arc).toHaveBeenCalledTimes(3);
    expect(context.closePath).toHaveBeenCalledTimes(2);
    expect(context.setLineDash).toHaveBeenCalledWith([6 * devicePixelRatio, 4 * devicePixelRatio]);

    const over = container.querySelector<HTMLElement>(".u-over");
    const top = Number.parseFloat(over?.style.top ?? "") * devicePixelRatio;
    const height = Number.parseFloat(over?.style.height ?? "") * devicePixelRatio;
    const caps = errorCaps(context);
    expect(caps).toHaveLength(4);
    for (const { y } of caps) {
      expect(y).toBeGreaterThan(top);
      expect(y).toBeLessThan(top + height);
    }
  });

  it("reads out the observations nearest to the pointer and clears on leave", async () => {
    stubCanvas2d(600, 400);
    const { container } = await renderChart({ series: DUAL });

    act(() => hover(container, 0.05));
    expect(tooltip()).toHaveTextContent("2026-01-01 09:00:00");
    expect(tooltip()).toHaveTextContent("T1 Q040 ± 2 μs");
    expect(tooltip()).toHaveTextContent("T2 echo Q01000 ± 50 ns");
    expect(hoverMarkers()).toHaveLength(2);
    await expectNoA11yViolations();

    act(() => hover(container, 0.5));
    // A measured zero is a value; the other series has none at this time.
    expect(tooltip()).toHaveTextContent(/14:00:00T1 Q00 μs$/);

    const over = container.querySelector(".u-over");
    act(() => {
      if (over) fireEvent.mouseLeave(over);
    });
    expect(screen.queryByTestId("time-series-tooltip")).not.toBeInTheDocument();
    expect(hoverMarkers()).toHaveLength(0);
  });

  it("gives an overlapping observation of another time its own time", async () => {
    stubCanvas2d(600, 400);
    const late = { ...q1, points: points([20 / 3600, 45], [10, 20]) };
    const { container } = await renderChart({ series: [q0, late] });

    act(() => hover(container, 0.05));

    expect(tooltip()).toHaveTextContent(/09:00:(00|20)/);
    expect(tooltip()).toHaveTextContent("T1 Q0");
    expect(tooltip()).toHaveTextContent("T1 Q1");
    expect(
      tooltip()
        .textContent?.match(/09:00:\d\d/g)
        ?.sort(),
    ).toEqual(["09:00:00", "09:00:20"]);
  });

  it("caps the tooltip when 64 qubits share a time and bounds the legend", async () => {
    stubCanvas2d(600, 400);
    const series = Array.from({ length: 64 }, (_, i) => ({
      ...q0,
      id: `primary:${i}`,
      label: `T1 Q${i}`,
      points: points([0, i], [10, i]),
    }));
    const { container } = await renderChart({ series });

    act(() => hover(container, 0.05));

    expect(hoverMarkers()).toHaveLength(8);
    expect(tooltip()).toHaveTextContent("+56 more");
    // The pointer is near the top, where the largest values are.
    expect(tooltip()).toHaveTextContent("T1 Q63");
    expect(tooltip()).not.toHaveTextContent(/T1 Q1\D/);
    expect(screen.getByRole("list")).toHaveClass("max-h-24", "overflow-y-auto");
    expect(screen.getAllByRole("listitem")).toHaveLength(64);
  });

  it.each([
    { times: "one time", seconds: 0, lines: 2 },
    { times: "their own times", seconds: 1, lines: 3 },
  ])("keeps the omitted count in a narrow chart of 64 qubits with $times", async (scenario) => {
    // A 320 by 400 px chart area leaves this canvas between its title and a full legend.
    const canvasHeight = 280;
    stubCanvas2d(320, canvasHeight);
    const series = Array.from({ length: 64 }, (_, i) => ({
      ...q0,
      id: `primary:${i}`,
      label: `Average readout fidelity of qubit Q${i}`,
      points: points([(i * scenario.seconds) / 3600, i, 0.5], [100, i]),
    }));
    const { container } = await renderChart({ series });

    act(() => hover(container, 0.05));

    const rows = within(tooltip()).getAllByTestId("time-series-tooltip-row");
    expect(rows.length).toBeGreaterThan(1);
    expect(tooltip()).toHaveTextContent(`+${64 - rows.length} more`);
    expect(hoverMarkers()).toHaveLength(rows.length);

    // happy-dom has no layout, so add up the tallest rows the line clamps allow at 16 px a line,
    // with the heading, the count, and 14 px of padding and border.
    for (const row of rows) {
      expect(row.querySelectorAll(".line-clamp-2")).toHaveLength(2);
      expect(row.querySelectorAll(".truncate").length).toBeLessThanOrEqual(scenario.lines - 2);
    }
    expect(rows.length * scenario.lines * 16 + 2 * 16 + 14).toBeLessThanOrEqual(canvasHeight);
    expect(tooltip().firstElementChild).toHaveClass("shrink-0");
    expect(tooltip().lastElementChild).toHaveClass("shrink-0");
    expect(tooltip().lastElementChild).toHaveTextContent(/^\+\d+ more$/);
  });

  it.each([2, 64])("survives losing hovered series when %d shrink to one", async (count) => {
    stubCanvas2d(600, 400);
    const series = Array.from({ length: count }, (_, i) => ({ ...q0, id: `primary:${i}` }));
    const { container, rerender } = await renderChart({ series });
    act(() => hover(container, 0.05));
    expect(hoverMarkers().length).toBeGreaterThan(1);

    rerender(chart({ series: SINGLE }));
    await act(async () => {});

    expect(screen.queryByTestId("time-series-tooltip")).not.toBeInTheDocument();
    expect(hoverMarkers()).toHaveLength(0);
    act(() => hover(container, 0.05));
    expect(tooltip()).toHaveTextContent("T1 Q040 ± 2 μs");
  });

  it("clamps a wide, tall tooltip inside a narrow chart", async () => {
    stubCanvas2d(320, 200);
    const { container } = await renderChart({ series: GROUPED });
    const box = () => ({ left: tooltip().style.left, top: tooltip().style.top });

    stubTooltipSize(300, 196);
    act(() => hover(container, 0.05));
    expect(box()).toEqual({ left: "0px", top: "4px" });

    stubTooltipSize(100, 40);
    act(() => hover(container, 0.95));
    expect(Number.parseFloat(box().left) + 100).toBeLessThanOrEqual(320);
    expect(box().top).toBe("8px");
  });

  it("zooms on drag, fits the values in view, and resets from the button", async () => {
    const { context } = stubCanvas2d(600, 400);
    const { container } = await renderChart({ series: [q1] });
    expect(resetButton()).not.toBeInTheDocument();
    const fullTicks = valueTicks(context);

    context.fillText.mockClear();
    await zoom(container, 0, 0.3);
    expect(resetButton()).toBeInTheDocument();
    // Only the first value, 30, is in view.
    const zoomed = valueTicks(context).map(Number);
    expect(Math.min(...zoomed)).toBeGreaterThan(25);
    await expectNoA11yViolations();

    context.fillText.mockClear();
    await act(async () => {
      fireEvent.click(legendButton(/Reset zoom/));
    });
    expect(resetButton()).not.toBeInTheDocument();
    expect(valueTicks(context)).toEqual(fullTicks.slice(-valueTicks(context).length));
  });

  it("fits both value axes to the points in view when zoomed past their midpoint", async () => {
    const { context } = stubCanvas2d(600, 400);
    const { container } = await renderChart({
      series: [
        { ...q0, points: points([0, 10, 2], [10, 1000, 100]) },
        { ...echo, points: points([0, -10, 3], [10, -900, 100]) },
      ],
    });
    expect(Math.max(...valueTicks(context).map(Number))).toBeGreaterThan(500);

    context.fillText.mockClear();
    // The off-screen points are nearer to the right edge than the ones in view.
    await zoom(container, 0, 0.8);

    const ticks = valueTicks(context).map(Number);
    const primary = ticks.filter((tick) => tick > 0);
    const secondary = ticks.filter((tick) => tick < 0);
    expect(Math.min(...primary)).toBeGreaterThanOrEqual(7);
    expect(Math.max(...primary)).toBeLessThanOrEqual(13);
    expect(Math.min(...secondary)).toBeGreaterThanOrEqual(-14);
    expect(Math.max(...secondary)).toBeLessThanOrEqual(-6);
  });

  it("zooms when the drag starts exactly at the first observation", async () => {
    const { context } = stubCanvas2d(606, 400);
    const { container } = await renderChart({
      series: [
        { ...q0, points: points([0, 10, 2], [10, 1000, 100]) },
        { ...echo, points: points([0, -10, 3], [10, -900, 100]) },
      ],
    });
    const over = container.querySelector<HTMLElement>(".u-over");
    expect(over).toHaveStyle({ width: "530px" });

    context.fillText.mockClear();
    // 3% of padding on each side puts the first observation at 0.03 / 1.06 of 530 px.
    await zoom(container, 15 / 530, 0.6);

    expect(resetButton()).toBeInTheDocument();
    expect(Math.max(...valueTicks(context).map(Number))).toBeLessThanOrEqual(13);
    expect(Math.min(...valueTicks(context).map(Number))).toBeGreaterThanOrEqual(-14);
  });

  it("zooms around a single observation and restores its day", async () => {
    stubCanvas2d(600, 400);
    const { container } = await renderChart({ series: [{ ...q0, points: points([0, 40]) }] });
    expect(resetButton()).not.toBeInTheDocument();

    // The only observation is at the center.
    await zoom(container, 0.5, 0.8);
    expect(resetButton()).toBeInTheDocument();

    await act(async () => {
      const over = container.querySelector(".u-over");
      if (over) fireEvent.doubleClick(over, { button: 0 });
    });
    expect(resetButton()).not.toBeInTheDocument();
  });

  it("restores the full range on double click", async () => {
    stubCanvas2d(600, 400);
    const { container } = await renderChart();
    await zoom(container, 0.4, 0.6);
    expect(resetButton()).toBeInTheDocument();

    await act(async () => {
      const over = container.querySelector(".u-over");
      if (over) fireEvent.doubleClick(over, { button: 0 });
    });

    expect(resetButton()).not.toBeInTheDocument();
  });

  it("reads out nothing when zoomed between observations", async () => {
    stubCanvas2d(600, 400);
    const { container } = await renderChart();
    await zoom(container, 0.15, 0.35);

    act(() => hover(container, 0.5));

    expect(screen.queryByTestId("time-series-tooltip")).not.toBeInTheDocument();
  });

  it("clears the hover readout when a zoom moves the markers", async () => {
    stubCanvas2d(600, 400);
    const { container } = await renderChart();
    act(() => hover(container, 0.05));
    expect(hoverMarkers()).toHaveLength(1);

    await zoom(container, 0.15, 0.35);

    expect(hoverMarkers()).toHaveLength(0);
  });

  it.each(["unmount", "rebuild"])("drops the document drag listener on %s", async (teardown) => {
    stubCanvas2d(600, 400);
    const active = trackDocumentMouseup();
    const { container, rerender, unmount } = await renderChart();
    const before = new Set(active);

    act(() => {
      startDrag(container, 0.2, 0.4);
    });
    expect(active.size).toBe(before.size + 1);

    if (teardown === "unmount") unmount();
    else rerender(chart({ series: [q0] }));

    expect(active).toEqual(before);
  });

  it("toggles a series in the curves, markers, tooltip, and summary", async () => {
    const { context } = stubCanvas2d(600, 400);
    const { container } = await renderChart({ series: DUAL });
    act(() => hover(container, 0.05));
    const button = legendButton(/^T1 Q0$/);

    context.arc.mockClear();
    context.closePath.mockClear();
    await act(async () => {
      fireEvent.click(button);
    });

    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(context.arc).not.toHaveBeenCalled();
    expect(context.closePath).toHaveBeenCalled();
    expect(tooltip()).not.toHaveTextContent("T1 Q0");
    expect(tooltip()).toHaveTextContent("T2 echo Q0");
    expect(hoverMarkers()).toHaveLength(1);
    expect(chartName()).toContain("1 of 2 series shown, 2 points");
    await expectNoA11yViolations();

    await act(async () => {
      fireEvent.click(button);
    });
    expect(context.arc).toHaveBeenCalled();
    expect(tooltip()).toHaveTextContent("T1 Q0");
  });

  it("isolates a series on double click and restores all on the next one", async () => {
    stubCanvas2d(600, 400);
    await renderChart({ series: [q0, q1, echo] });
    const pressed = () =>
      screen.getAllByRole("button").map((button) => button.getAttribute("aria-pressed"));
    const doubleClick = async (button: HTMLElement) =>
      act(async () => {
        fireEvent.click(button);
        fireEvent.click(button);
        fireEvent.doubleClick(button);
      });

    await doubleClick(legendButton(/^T1 Q1$/));
    expect(pressed()).toEqual(["false", "true", "false"]);

    await doubleClick(legendButton(/^T1 Q1$/));
    expect(pressed()).toEqual(["true", "true", "true"]);
  });

  it("keeps a hidden series hidden when new data or a theme rebuilds the chart", async () => {
    const { context } = stubCanvas2d(600, 400);
    const { container, rerender } = await renderChart({ series: DUAL });
    await act(async () => {
      fireEvent.click(legendButton(/^T1 Q0$/));
    });

    context.arc.mockClear();
    theme.isDark = true;
    rerender(chart({ series: [{ ...q0, color: chartTheme(true).accent }, echo] }));
    await act(async () => {});

    expect(legendButton(/^T1 Q0$/)).toHaveAttribute("aria-pressed", "false");
    expect(context.arc).not.toHaveBeenCalled();
    expect(container.querySelectorAll(".uplot")).toHaveLength(1);
  });

  it("says so when every series is hidden", async () => {
    stubCanvas2d(600, 400);
    const { container } = await renderChart();
    await act(async () => {
      fireEvent.click(legendButton(/^T1 Q0$/));
    });
    act(() => hover(container, 0.05));

    expect(screen.queryByTestId("time-series-tooltip")).not.toBeInTheDocument();
    expect(chartName()).toBe("T1 Time Series. All series hidden");
  });

  it("follows the container size and clears the hover readout until the pointer moves", async () => {
    const { layout } = stubCanvas2d(900, 500);
    const { container } = await renderChart();
    act(() => hover(container, 0.95));
    expect(tooltip()).toBeInTheDocument();

    layout.width = 320;
    layout.height = 300;
    await act(async () => resize());
    expect(container.querySelector(".u-wrap")).toHaveStyle({ width: "320px", height: "300px" });
    expect(screen.queryByTestId("time-series-tooltip")).not.toBeInTheDocument();
    expect(hoverMarkers()).toHaveLength(0);

    act(() => hover(container, 0.95));
    expect(Number.parseFloat(hoverMarkers()[0].style.left)).toBeLessThanOrEqual(320);

    // A hidden container reports no size; the last one stays.
    layout.width = 0;
    await act(async () => resize());
    expect(container.querySelector(".u-wrap")).toHaveStyle({ width: "320px" });
  });

  it("keeps secondary text at 4.5:1 or more in both themes", async () => {
    stubCanvas2d(600, 400);
    const late = { ...q1, points: points([20 / 3600, 45], [10, 20]) };
    const { container } = await renderChart({ series: [q0, late] });
    act(() => hover(container, 0.05));

    const time = tooltip().querySelector("[class*='text-base-content/']");
    expect(time).not.toBeNull();
    for (const element of [time, screen.getByText("T1 Time Series"), legendButton(/^T1 Q0$/)]) {
      if (element) expectReadableText(element);
    }
  });

  it("destroys the canvas and disconnects the observer on unmount", async () => {
    stubCanvas2d(600, 400);
    const { container, unmount } = await renderChart();
    const root = container.querySelector(".uplot");
    expect(root?.isConnected).toBe(true);

    unmount();

    expect(root?.parentElement).toBeNull();
    expect(disconnect).toHaveBeenCalledOnce();
  });
});
