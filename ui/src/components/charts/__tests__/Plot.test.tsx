import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import Plot from "@/components/charts/Plot";

type Listener = (payload: unknown) => void;

const plotly = vi.hoisted(() => {
  const listeners = new Map<string, Listener[]>();
  return {
    listeners,
    react: vi.fn(async (div: HTMLElement) =>
      Object.assign(div, {
        on: (event: string, handler: Listener) => {
          listeners.set(event, [...(listeners.get(event) ?? []), handler]);
        },
        removeAllListeners: (event: string) => listeners.delete(event),
      }),
    ),
    purge: vi.fn(),
    resize: vi.fn(),
  };
});

vi.mock("plotly.js-dist-min", () => ({
  default: {
    react: plotly.react,
    purge: plotly.purge,
    Plots: { resize: plotly.resize },
  },
}));

vi.mock("@/contexts/ThemeContext", () => ({
  useIsDarkTheme: () => false,
}));

const data = [{ x: [1], y: [2], type: "scatter" as const }];
const layout = { title: { text: "T1" } };

async function flush() {
  await act(async () => {});
}

describe("Plot", () => {
  beforeEach(() => {
    plotly.listeners.clear();
    plotly.react.mockClear();
    plotly.purge.mockClear();
  });

  afterEach(() => {
    cleanup();
  });

  it("updates the chart in place and purges it only on unmount", async () => {
    const onPurge = vi.fn();
    const { rerender, unmount } = render(<Plot data={data} layout={layout} onPurge={onPurge} />);
    await flush();
    expect(plotly.react).toHaveBeenCalledTimes(1);

    const nextData = [{ x: [1, 2], y: [2, 3], type: "scatter" as const }];
    rerender(<Plot data={nextData} layout={{ title: { text: "T2" } }} onPurge={() => {}} />);
    await flush();
    expect(plotly.react).toHaveBeenCalledTimes(2);
    expect(plotly.purge).not.toHaveBeenCalled();

    unmount();
    expect(plotly.purge).toHaveBeenCalledTimes(1);
    expect(onPurge).not.toHaveBeenCalled();
  });

  it("calls the latest onPurge with the latest figure on unmount", async () => {
    const firstPurge = vi.fn();
    const latestPurge = vi.fn();
    const { rerender, unmount } = render(<Plot data={data} layout={layout} onPurge={firstPurge} />);
    await flush();
    const nextData = [{ x: [3], y: [4], type: "scatter" as const }];
    rerender(<Plot data={nextData} layout={layout} onPurge={latestPurge} />);
    await flush();

    unmount();
    expect(firstPurge).not.toHaveBeenCalled();
    expect(latestPurge).toHaveBeenCalledTimes(1);
    expect(latestPurge.mock.calls[0][0].data).toBe(nextData);
  });

  it("does not redraw when only a callback identity changes, and dispatches to the latest", async () => {
    const firstClick = vi.fn();
    const latestClick = vi.fn();
    const { rerender } = render(<Plot data={data} layout={layout} onClick={firstClick} />);
    await flush();
    rerender(<Plot data={data} layout={layout} onClick={latestClick} />);
    await flush();
    expect(plotly.react).toHaveBeenCalledTimes(1);

    const event = { points: [] };
    for (const listener of plotly.listeners.get("plotly_click") ?? []) listener(event);
    expect(firstClick).not.toHaveBeenCalled();
    expect(latestClick).toHaveBeenCalledWith(event);
  });

  it("keeps one listener per event across repeated data and layout updates", async () => {
    const onClick = vi.fn();
    const { rerender } = render(<Plot data={data} layout={layout} onClick={onClick} />);
    await flush();
    for (let index = 1; index <= 3; index += 1) {
      const nextData = [{ x: [index], y: [index], type: "scatter" as const }];
      rerender(
        <Plot data={nextData} layout={{ title: { text: `T${index}` } }} onClick={onClick} />,
      );
      await flush();
    }
    expect(plotly.react).toHaveBeenCalledTimes(4);

    for (const event of [
      "plotly_selected",
      "plotly_click",
      "plotly_hover",
      "plotly_unhover",
      "plotly_relayout",
    ]) {
      expect(plotly.listeners.get(event)).toHaveLength(1);
    }
    for (const listener of plotly.listeners.get("plotly_click") ?? []) listener({ points: [] });
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});
