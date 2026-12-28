import type uPlot from "uplot";

import type { ChartTheme } from "@/lib/chartTheme";
import { sansFontFamily } from "@/lib/fonts";

/** Font size of ticks and axis labels, in px. */
export const AXIS_FONT_SIZE = 11;

/**
 * Binds uPlot's drag-end listener so it can be removed. uPlot adds it to `document` when a drag
 * starts and drops it only on mouseup, so destroying the chart in mid-drag would leave it there.
 */
export function trackDragEnd() {
  let listener: uPlot.Cursor.MouseListener | null = null;
  const release = () => {
    if (listener) document.removeEventListener("mouseup", listener);
    listener = null;
  };
  const bind: uPlot.Cursor.MouseListenerFactory = (_u, _target, handler) => {
    release();
    listener = (event) => (event.button === 0 ? handler(event) : null);
    return listener;
  };
  return { bind, release };
}

/** Axis chrome shared by every uPlot chart; each chart adds its size, label, and tick text. */
export function themedAxis(theme: ChartTheme): uPlot.Axis {
  const line = { stroke: theme.grid, width: 1 };
  const font = `${AXIS_FONT_SIZE}px ${sansFontFamily}`;
  return {
    stroke: theme.muted,
    font,
    labelFont: font,
    labelSize: 18,
    labelGap: 2,
    gap: 4,
    grid: line,
    ticks: { ...line, size: 4 },
  };
}
