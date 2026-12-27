import { memo, useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";

import { alignCdfs, formatTicks, heldIndex, type Cdf } from "@/components/charts/cdf";
import { CdfLegend } from "@/components/charts/CdfLegend";
import { CdfTooltip } from "@/components/charts/CdfTooltip";
import { useIsDarkTheme } from "@/contexts/ThemeContext";
import { chartTheme, seriesColor, type ChartTheme } from "@/lib/chartTheme";
import { sansFontFamily } from "@/lib/fonts";

export interface CdfSeries {
  /** Identifies the series in this chart; its shown or hidden state follows the ID. */
  id: string;
  label: string;
  cdf: Cdf;
  /** Index into the shared series palette. Defaults to the accent color. */
  colorIndex?: number;
}

interface CdfChartProps {
  /** Memoize this array: a new identity rebuilds the canvas. */
  series: readonly CdfSeries[];
  /** Name of the measured quantity, shown on the x axis with its unit. */
  title: string;
  unit: string;
  /** Canvas height in px, without the legend. */
  height: number;
  showLegend?: boolean;
}

interface HoverState {
  /** Value under the crosshair, which may lie between two observations. */
  value: number;
  /** Crosshair position in px from the left edge of the chart. */
  left: number;
  /** Per series: the level it holds at `value`, and that level's px from the chart's top. */
  levels: { percent: number; top: number }[];
}

const steppedPath = uPlot.paths.stepped?.({ align: 1 });

function drawMedian(u: uPlot, median: number, color: string) {
  const { min, max } = u.scales.x;
  // Drag zoom can move the median out of view.
  if (min == null || max == null || median < min || median > max) return;

  const x = u.valToPos(median, "x", true);
  const { ctx } = u;
  ctx.save();
  ctx.strokeStyle = color;
  ctx.lineWidth = uPlot.pxRatio;
  ctx.setLineDash([3 * uPlot.pxRatio, 3 * uPlot.pxRatio]);
  ctx.beginPath();
  ctx.moveTo(x, u.valToPos(0, "y", true));
  ctx.lineTo(x, u.valToPos(50, "y", true));
  ctx.stroke();
  ctx.restore();
}

/** Reads each series at the crosshair, or returns `null` when the pointer is off the plot. */
function readHover(u: uPlot, x: readonly number[], ys: readonly number[][]): HoverState | null {
  const { left } = u.cursor;
  if (left == null || left < 0) return null;
  // `u.cursor.idx` is the nearest vertex, which can be the next step or outside a zoomed range.
  const value = u.posToVal(left, "x");
  const index = heldIndex(x, value);
  return {
    value,
    left: u.bbox.left / uPlot.pxRatio + left,
    levels: ys.map((y) => ({
      percent: y[index],
      top: u.bbox.top / uPlot.pxRatio + u.valToPos(y[index], "y"),
    })),
  };
}

/**
 * Binds uPlot's drag-end listener so it can be removed. uPlot adds it to `document` when a drag
 * starts and drops it only on mouseup, so destroying the chart in mid-drag would leave it there.
 */
function trackDragEnd() {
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

function themedAxis(theme: ChartTheme): uPlot.Axis {
  const line = { stroke: theme.grid, width: 1 };
  return {
    stroke: theme.muted,
    font: `11px ${sansFontFamily}`,
    labelFont: `11px ${sansFontFamily}`,
    labelSize: 18,
    labelGap: 2,
    gap: 4,
    grid: line,
    ticks: { ...line, size: 4 },
    values: (_u, splits, _axisIdx, _space, increment) => formatTicks(splits, increment),
  };
}

/**
 * Empirical CDFs drawn on a 2D canvas, each with a dotted line at its median. uPlot keeps this
 * chart, which the Overview and Metrics pages show on load, independent of the Plotly bundle.
 */
export const CdfChart = memo(function CdfChart({
  series,
  title,
  unit,
  height,
  showLegend = false,
}: CdfChartProps) {
  const isDark = useIsDarkTheme();
  const theme = chartTheme(isDark);
  const hostRef = useRef<HTMLDivElement>(null);
  const plotRef = useRef<uPlot | null>(null);
  const [hover, setHover] = useState<HoverState | null>(null);
  const [hiddenIds, setHiddenIds] = useState<ReadonlySet<string>>(new Set());
  const colors = useMemo(
    () =>
      series.map(({ colorIndex }) =>
        colorIndex === undefined ? theme.accent : seriesColor(theme, colorIndex),
      ),
    [series, theme],
  );

  useEffect(() => {
    const host = hostRef.current;
    // uPlot assumes a 2D context. Without one, the legend and accessible name still render.
    if (!host || !document.createElement("canvas").getContext("2d")) return;

    const { x, ys } = alignCdfs(series.map(({ cdf }) => cdf));
    const axis = themedAxis(theme);
    const dragEnd = trackDragEnd();

    const plot = new uPlot(
      {
        width: host.clientWidth,
        height,
        padding: [8, 16, 0, 0],
        legend: { show: false },
        // The hover dots are drawn below, at the held level instead of the nearest vertex.
        cursor: { y: false, points: { show: false }, bind: { mouseup: dragEnd.bind } },
        scales: { x: { time: false }, y: { range: [0, 100] } },
        axes: [
          { ...axis, size: 24, label: `${title} (${unit})` },
          { ...axis, size: 36, label: "Cumulative %" },
        ],
        series: [
          {},
          ...series.map(({ label }, index) => ({
            label,
            stroke: colors[index],
            width: 2,
            paths: steppedPath,
            points: { show: false },
          })),
        ],
        hooks: {
          draw: [
            (u) =>
              series.forEach(({ cdf }, i) => {
                if (u.series[i + 1].show) drawMedian(u, cdf.median, colors[i]);
              }),
          ],
          setCursor: [(u) => setHover(readHover(u, x, ys))],
        },
      },
      [x, ...ys],
      host,
    );
    plotRef.current = plot;

    const observer = new ResizeObserver(() => {
      const width = host.clientWidth;
      if (width === 0 || width === plot.width) return;
      plot.setSize({ width, height });
      // uPlot rescales its cursor without firing `setCursor`, so the readout would keep its old
      // position. The next pointer move brings it back.
      setHover(null);
    });
    observer.observe(host);

    return () => {
      observer.disconnect();
      dragEnd.release();
      plot.destroy();
      plotRef.current = null;
      setHover(null);
    };
  }, [series, colors, theme, title, unit, height]);

  // Declared after the effect above and with its dependencies, so a rebuilt chart, which shows
  // every series, hides them again before its first draw.
  useEffect(() => {
    const plot = plotRef.current;
    if (!plot) return;
    series.forEach(({ id }, index) => {
      const show = !hiddenIds.has(id);
      if (plot.series[index + 1].show !== show) plot.setSeries(index + 1, { show });
    });
  }, [hiddenIds, series, colors, theme, title, unit, height]);

  const toggle = (id: string) =>
    setHiddenIds((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const isolate = (id: string) =>
    setHiddenIds((current) => {
      const others = series.filter((item) => item.id !== id).map((item) => item.id);
      const isIsolated = !current.has(id) && others.every((other) => current.has(other));
      return new Set(isIsolated ? [] : others);
    });

  const items = series.map(({ id, label, cdf }, index) => ({
    id,
    label,
    color: colors[index],
    n: cdf.n,
    median: cdf.median,
    visible: !hiddenIds.has(id),
    level: hover?.levels[index],
  }));
  const visibleItems = items.filter((item) => item.visible);
  const hovered = visibleItems.flatMap(({ level, ...item }) =>
    level ? [{ ...item, ...level }] : [],
  );

  const summary = visibleItems
    .map(({ label, n, median }) => `${label}: n=${n}, median ${median.toFixed(2)} ${unit}`)
    .join("; ");

  return (
    <div className="w-full">
      <div className="relative w-full" style={{ height }}>
        {/* Out of flow, so the fixed-width canvas never keeps its container from shrinking. */}
        <div
          ref={hostRef}
          role="img"
          aria-label={`CDF chart. ${summary || "All series hidden"}`}
          className="absolute inset-0 overflow-hidden [&_.u-select]:bg-base-content/10!"
        />
        {hover && hovered.length > 0 && (
          <>
            {hovered.map(({ id, color, top }) => (
              <span
                key={id}
                aria-hidden="true"
                className="pointer-events-none absolute size-1.5 -translate-1/2 rounded-full"
                style={{ left: hover.left, top, backgroundColor: color }}
              />
            ))}
            <CdfTooltip
              anchor={hover.left}
              heading={`${hover.value.toFixed(3)} ${unit}`}
              rows={hovered}
            />
          </>
        )}
      </div>
      {showLegend && <CdfLegend items={items} onToggle={toggle} onIsolate={isolate} />}
    </div>
  );
});
