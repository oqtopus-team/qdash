import { RotateCcw } from "lucide-react";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";

import {
  TIME_AXIS_LABEL,
  alignTimeSeries,
  formatMeasurement,
  formatTimestamp,
  formatTimeTicks,
  formatValueTicks,
  fullTimeRange,
  observationsNear,
  valueRange,
  type AlignedTimeSeries,
  type Observation,
  type TimeSeries,
  type TimeSeriesAxis,
  type TimeSeriesMarker,
} from "@/components/charts/timeSeries";
import { TimeSeriesLegend } from "@/components/charts/TimeSeriesLegend";
import { TimeSeriesTooltip } from "@/components/charts/TimeSeriesTooltip";
import { AXIS_FONT_SIZE, themedAxis, trackDragEnd } from "@/components/charts/uplotSupport";
import { useSeriesVisibility } from "@/components/charts/useSeriesVisibility";
import { useIsDarkTheme } from "@/contexts/ThemeContext";
import { chartTheme } from "@/lib/chartTheme";
import { sansFontFamily } from "@/lib/fonts";
import { DEFAULT_TIMEZONE } from "@/lib/utils/datetime";

interface TimeSeriesChartProps {
  /** Memoize this array: a new identity rebuilds the canvas and resets the zoom. */
  series: readonly TimeSeries[];
  title: string;
  /** Label of the left y axis, with its unit. */
  primaryLabel: string;
  /** Label of the right y axis, drawn when a series uses it. */
  secondaryLabel?: string;
  showLegend?: boolean;
}

interface HoveredObservation extends Observation {
  /** Marker position in px from the top left corner of the canvas. */
  left: number;
  top: number;
}

interface HoverState {
  /** The data `seriesIndex` refers to; the readout is void once the chart has other data. */
  data: AlignedTimeSeries;
  nearest: HoveredObservation;
  /** The observations nearest to the pointer, in series order. */
  shown: HoveredObservation[];
  /** Observations under the pointer beyond the ones in `shown`. */
  omitted: number;
}

/** Tooltip rows shown at once; a chart may plot every qubit of a chip at one time. */
const MAX_HOVER_ROWS = 8;
/** Heights in px of a tooltip text line, and of the tooltip with its heading and row count only. */
const TOOLTIP_LINE_HEIGHT = 16;
const TOOLTIP_FRAME_HEIGHT = 46;
/** Distance in px within which markers overlap and are read out together. */
const HOVER_RADIUS = 4;

const MARKER_RADIUS: Record<TimeSeriesMarker, number> = { circle: 3.5, diamond: 4.5 };
const ERROR_CAP_HALF_WIDTH = 3;

function scaleOf(u: uPlot, seriesIndex: number): string {
  return u.series[seriesIndex + 1].scale ?? "primary";
}

/** Draws one series' error bars and markers, in canvas px like every uPlot draw hook. */
function drawObservations(
  u: uPlot,
  observations: readonly Observation[],
  scale: string,
  color: string,
  marker: TimeSeriesMarker,
) {
  const { min, max } = u.scales.x;
  if (min == null || max == null) return;
  const { ctx, bbox } = u;
  const ratio = uPlot.pxRatio;
  const radius = MARKER_RADIUS[marker] * ratio;
  const cap = ERROR_CAP_HALF_WIDTH * ratio;
  const inView = observations.filter(({ x }) => x >= min && x <= max);

  ctx.save();
  // uPlot clips only its own paths, and a marker at a zoomed edge would cover the axis.
  ctx.beginPath();
  ctx.rect(bbox.left, bbox.top, bbox.width, bbox.height);
  ctx.clip();
  ctx.setLineDash([]);
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 1.5 * ratio;

  ctx.beginPath();
  for (const { x, value, error } of inView) {
    if (error === null || error <= 0) continue;
    const left = u.valToPos(x, "x", true);
    const top = u.valToPos(value + error, scale, true);
    const bottom = u.valToPos(value - error, scale, true);
    ctx.moveTo(left, top);
    ctx.lineTo(left, bottom);
    for (const end of [top, bottom]) {
      ctx.moveTo(left - cap, end);
      ctx.lineTo(left + cap, end);
    }
  }
  ctx.stroke();

  ctx.beginPath();
  for (const { x, value } of inView) {
    const left = u.valToPos(x, "x", true);
    const top = u.valToPos(value, scale, true);
    if (marker === "circle") {
      ctx.moveTo(left + radius, top);
      ctx.arc(left, top, radius, 0, 2 * Math.PI);
    } else {
      ctx.moveTo(left, top - radius);
      ctx.lineTo(left + radius, top);
      ctx.lineTo(left, top + radius);
      ctx.lineTo(left - radius, top);
      ctx.closePath();
    }
  }
  ctx.fill();
  ctx.restore();
}

/** Time of an observation beside the heading's: nothing when equal, else its differing part. */
function timeBeside(seconds: number, heading: number): string | undefined {
  const [date, time] = formatTimestamp(seconds).split(" ");
  const [headingDate, headingTime] = formatTimestamp(heading).split(" ");
  if (date === headingDate) return time === headingTime ? undefined : time;
  const isSameYear = date.slice(0, 4) === headingDate.slice(0, 4);
  return `${isSameYear ? date.slice(5) : date} ${time}`;
}

/**
 * Rows that fit a chart of this height even if each one wraps to the most lines that
 * `TimeSeriesTooltip` allows, so its row count below them is never cut off.
 */
function hoverRowLimit(height: number, hasOtherTimes: boolean): number {
  const rowHeight = TOOLTIP_LINE_HEIGHT * (hasOtherTimes ? 3 : 2);
  const fitting = Math.floor((height - TOOLTIP_FRAME_HEIGHT) / rowHeight);
  return Math.min(Math.max(fitting, 1), MAX_HOVER_ROWS);
}

/** Reads the visible observations at the crosshair, or `null` when the pointer is off the plot. */
function readHover(u: uPlot, data: AlignedTimeSeries): HoverState | null {
  const { left, top } = u.cursor;
  const { min, max } = u.scales.x;
  if (left == null || top == null || left < 0 || min == null || max == null) return null;

  const { bbox } = u;
  const ratio = uPlot.pxRatio;
  const secondsPerPx = ((max - min) * ratio) / bbox.width;
  const byDistance = observationsNear(
    data.observations,
    u.posToVal(left, "x"),
    HOVER_RADIUS * secondsPerPx,
    ({ x, seriesIndex }) => x >= min && x <= max && u.series[seriesIndex + 1].show !== false,
  )
    .map((observation) => ({
      ...observation,
      left: u.valToPos(observation.x, "x"),
      top: u.valToPos(observation.value, scaleOf(u, observation.seriesIndex)),
    }))
    .sort((a, b) => Math.hypot(a.left - left, a.top - top) - Math.hypot(b.left - left, b.top - top))
    .map((hovered) => ({
      ...hovered,
      left: hovered.left + bbox.left / ratio,
      top: hovered.top + bbox.top / ratio,
    }));
  if (byDistance.length === 0) return null;

  const nearest = byDistance[0];
  const hasOtherTimes = byDistance
    .slice(0, MAX_HOVER_ROWS)
    .some(({ x }) => timeBeside(x, nearest.x) !== undefined);
  const shown = byDistance.slice(0, hoverRowLimit(u.height, hasOtherTimes));
  return {
    data,
    nearest,
    shown: shown.sort((a, b) => a.seriesIndex - b.seriesIndex || a.x - b.x),
    omitted: byDistance.length - shown.length,
  };
}

/**
 * Whether uPlot asks for the range of all data, as it does at first and on a double click, instead
 * of a zoom. It then passes the first and last time, or a wider span after a single one. A zoom
 * can also start exactly at the first time, but is always narrower than the padded full range.
 */
function isAutoRange(
  min: number | null,
  max: number | null,
  x: readonly number[],
  [fullMin, fullMax]: [number, number],
): boolean {
  if (min === null || max === null || min !== x[0]) return false;
  return (x.length > 1 && max === x[x.length - 1]) || max - min >= fullMax - fullMin;
}

/** Width of a value axis that fits its longest tick label. */
function valueAxisSize(u: uPlot, labels: string[] | null): number {
  // uPlot asks once before it has any ticks.
  if (!labels) return 40;
  const { ctx } = u;
  ctx.save();
  ctx.font = `${AXIS_FONT_SIZE}px ${sansFontFamily}`;
  const width = Math.max(0, ...labels.map((label) => ctx.measureText(label).width));
  ctx.restore();
  return Math.ceil(width) + 10;
}

/**
 * Measurements over time, drawn on a 2D canvas with markers and error bars. Series on the
 * secondary axis use dashed lines and diamonds by default. The chart fills its container's height;
 * dragging zooms the time axis, and each value axis then fits what is in view.
 */
export const TimeSeriesChart = memo(function TimeSeriesChart({
  series,
  title,
  primaryLabel,
  secondaryLabel = "",
  showLegend = false,
}: TimeSeriesChartProps) {
  const isDark = useIsDarkTheme();
  const theme = chartTheme(isDark);
  const hostRef = useRef<HTMLDivElement>(null);
  const plotRef = useRef<uPlot | null>(null);
  const [hoverState, setHover] = useState<HoverState | null>(null);
  const [isZoomed, setIsZoomed] = useState(false);
  const { hiddenIds, toggle, isolate } = useSeriesVisibility(series);
  const data = useMemo(() => alignTimeSeries(series), [series]);
  // New data renders once before the effect below clears the old readout, whose series may be gone.
  const hover = hoverState?.data === data ? hoverState : null;
  const items = useMemo(
    () =>
      series.map(({ id, label, color, axis, unit, dashed, marker }) => ({
        id,
        label,
        color,
        unit,
        axis,
        dashed: dashed ?? axis === "secondary",
        marker: marker ?? (axis === "secondary" ? "diamond" : "circle"),
      })),
    [series],
  );

  useEffect(() => {
    const host = hostRef.current;
    // uPlot assumes a 2D context. Without one, the legend and accessible name still render.
    if (!host || !document.createElement("canvas").getContext("2d")) return;

    const { x, ys, observations } = data;
    const bySeries = items.map((_, index) =>
      observations.filter(({ seriesIndex }) => seriesIndex === index),
    );
    const fullRange = fullTimeRange(x);
    const hasPrimary = items.some(({ axis }) => axis === "primary");
    const hasSecondary = items.some(({ axis }) => axis === "secondary");
    const isDual = hasPrimary && hasSecondary;
    const base = themedAxis(theme);
    const dragEnd = trackDragEnd();

    // Time range in view. uPlot ranges x before the value scales, but updates `u.scales.x` only
    // after them, and its visible indices can include a neighbor outside the range.
    let view: uPlot.Range.MinMax = [null, null];
    const timeScale: uPlot.Scale = {
      time: true,
      range: (_u, min, max) => {
        view = fullRange && isAutoRange(min, max, x, fullRange) ? fullRange : [min, max];
        return view;
      },
    };

    const valueScale = (axis: TimeSeriesAxis): uPlot.Scale => {
      const all = observations.filter(({ seriesIndex }) => items[seriesIndex].axis === axis);
      return {
        // uPlot's own limits ignore the error bars.
        range: (u) => {
          const [from, to] = view;
          const shown = all.filter(({ seriesIndex }) => u.series[seriesIndex + 1].show !== false);
          const inView = shown.filter(
            (observation) =>
              observation.x >= (from ?? -Infinity) && observation.x <= (to ?? Infinity),
          );
          // Between two observations only their line is in view, so keep the unzoomed range.
          return valueRange([inView, shown, all].find(({ length }) => length > 0) ?? []);
        },
      };
    };

    const valueAxis = (axis: TimeSeriesAxis): uPlot.Axis => {
      const isRight = axis === "secondary";
      return {
        ...base,
        scale: axis,
        side: isRight ? 1 : 3,
        // Two scales are told apart by the colors the parameter controls use for them.
        stroke: isDual ? (isRight ? theme.secondary : theme.accent) : base.stroke,
        grid: { ...base.grid, show: !isRight || !isDual },
        size: valueAxisSize,
        label: isRight ? secondaryLabel : primaryLabel,
        values: (_u, splits, _axisIdx, _space, increment) => formatValueTicks(splits, increment),
      };
    };

    const plot = new uPlot(
      {
        width: host.clientWidth,
        height: host.clientHeight,
        padding: [8, hasSecondary ? 0 : 16, 0, hasPrimary ? 0 : 16],
        legend: { show: false },
        // The hover markers are drawn below, one per observation. A drag shorter than `dist` is
        // a click, so an unsteady double click does not zoom.
        cursor: {
          y: false,
          points: { show: false },
          drag: { dist: 5 },
          bind: { mouseup: dragEnd.bind },
        },
        tzDate: (seconds) => uPlot.tzDate(new Date(seconds * 1000), DEFAULT_TIMEZONE),
        scales: {
          x: timeScale,
          ...(hasPrimary && { primary: valueScale("primary") }),
          ...(hasSecondary && { secondary: valueScale("secondary") }),
        },
        axes: [
          {
            ...base,
            size: 40,
            space: 80,
            label: TIME_AXIS_LABEL,
            values: (_u, splits, _axisIdx, _space, increment) => formatTimeTicks(splits, increment),
          },
          ...(hasPrimary ? [valueAxis("primary")] : []),
          ...(hasSecondary ? [valueAxis("secondary")] : []),
        ],
        series: [
          {},
          ...items.map(({ label, color, axis, dashed }) => ({
            label,
            scale: axis,
            stroke: color,
            width: 2,
            dash: dashed ? [6 * uPlot.pxRatio, 4 * uPlot.pxRatio] : undefined,
            spanGaps: true,
            points: { show: false },
          })),
        ],
        hooks: {
          drawSeries: [
            (u, index) => {
              const { color, marker } = items[index - 1];
              drawObservations(u, bySeries[index - 1], scaleOf(u, index - 1), color, marker);
            },
          ],
          setCursor: [(u) => setHover(readHover(u, data))],
          setScale: [
            (u, key) => {
              if (key !== "x" || !fullRange) return;
              const { min, max } = u.scales.x;
              setIsZoomed(min != null && max != null && (min > fullRange[0] || max < fullRange[1]));
            },
          ],
        },
      },
      [x, ...ys],
      host,
    );
    plotRef.current = plot;

    const observer = new ResizeObserver(() => {
      const { clientWidth: width, clientHeight: height } = host;
      if (width === 0 || height === 0) return;
      if (width === plot.width && height === plot.height) return;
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
      setIsZoomed(false);
    };
  }, [data, items, theme, primaryLabel, secondaryLabel]);

  // Declared after the effect above and with its dependencies, so a rebuilt chart, which shows
  // every series, hides them again before its first draw.
  useEffect(() => {
    const plot = plotRef.current;
    if (!plot) return;
    const changed = items.flatMap(({ id }, index) =>
      plot.series[index + 1].show === hiddenIds.has(id) ? [index + 1] : [],
    );
    if (changed.length === 0) return;
    plot.batch(() =>
      changed.forEach((index) => plot.setSeries(index, { show: !plot.series[index].show })),
    );
    // A keyboard toggle can happen with the pointer on the plot.
    setHover(readHover(plot, data));
  }, [hiddenIds, data, items, theme, primaryLabel, secondaryLabel]);

  const resetZoom = () => {
    const range = fullTimeRange(data.x);
    if (range) plotRef.current?.setScale("x", { min: range[0], max: range[1] });
  };

  const summary = useMemo(() => {
    const isVisible = ({ seriesIndex }: Observation) => !hiddenIds.has(items[seriesIndex].id);
    const visible = data.observations.filter(isVisible);
    if (visible.length === 0) return items.length > 0 ? "All series hidden" : "No data";
    const count = items.filter(({ id }) => !hiddenIds.has(id)).length;
    const first = formatTimestamp(visible[0].x);
    const last = formatTimestamp(visible[visible.length - 1].x);
    return `${count} of ${items.length} series shown, ${visible.length} ${visible.length === 1 ? "point" : "points"} from ${first} to ${last}`;
  }, [data, items, hiddenIds]);

  const hovered = hover?.shown.flatMap((observation, index) => {
    const item: (typeof items)[number] | undefined = items[observation.seriesIndex];
    if (!item) return [];
    return {
      ...item,
      left: observation.left,
      top: observation.top,
      key: `${observation.seriesIndex}:${index}`,
      measurement: formatMeasurement(observation.value, observation.error, item.unit),
      time: timeBeside(observation.x, hover.nearest.x),
    };
  });

  return (
    <div className="flex h-full w-full flex-col">
      <div className="flex h-6 shrink-0 items-center justify-between gap-2">
        <span className="truncate text-xs font-medium text-base-content/80" title={title}>
          {title}
        </span>
        {isZoomed && (
          <button type="button" className="btn btn-ghost btn-xs shrink-0" onClick={resetZoom}>
            <RotateCcw data-icon="inline-start" aria-hidden="true" />
            Reset zoom
          </button>
        )}
      </div>
      <div className="relative min-h-0 w-full flex-1">
        {/* Out of flow, so the fixed-size canvas never keeps its container from shrinking. */}
        <div
          ref={hostRef}
          role="img"
          aria-label={`${title}. ${summary}`}
          className="absolute inset-0 overflow-hidden [&_.u-select]:bg-base-content/10!"
        />
        {hover && hovered && (
          <>
            {hovered.map(({ key, color, marker, left, top }) => (
              <span
                key={key}
                aria-hidden="true"
                data-testid="time-series-hover-marker"
                className={`pointer-events-none absolute size-2.5 -translate-1/2 border-2 border-base-100 ${
                  marker === "circle" ? "rounded-full" : "rotate-45"
                }`}
                style={{ left, top, backgroundColor: color }}
              />
            ))}
            <TimeSeriesTooltip
              anchor={hover.nearest.left}
              heading={formatTimestamp(hover.nearest.x)}
              rows={hovered}
              omitted={hover.omitted}
            />
          </>
        )}
      </div>
      {showLegend && (
        <TimeSeriesLegend
          items={items}
          hiddenIds={hiddenIds}
          onToggle={toggle}
          onIsolate={isolate}
        />
      )}
    </div>
  );
});
