import { ChartTooltip } from "@/components/charts/ChartTooltip";
import { SeriesGlyph } from "@/components/charts/SeriesGlyph";
import type { TimeSeriesMarker } from "@/components/charts/timeSeries";

interface TimeSeriesTooltipRow {
  key: string;
  label: string;
  color: string;
  dashed: boolean;
  marker: TimeSeriesMarker;
  /** Value with its error and unit. */
  measurement: string;
  /** Time of the observation when it differs from the heading. */
  time?: string;
}

interface TimeSeriesTooltipProps {
  /** Position in px of the hovered observation from the left edge of the positioned parent. */
  anchor: number;
  /** Time of the hovered observation. */
  heading: string;
  rows: readonly TimeSeriesTooltipRow[];
  /** Observations under the pointer left out of `rows`. */
  omitted: number;
}

/**
 * Observations under the pointer. A row takes at most two lines, or three with its own time; the
 * chart limits the rows by that height, and the heading and row count never shrink.
 */
export function TimeSeriesTooltip({ anchor, heading, rows, omitted }: TimeSeriesTooltipProps) {
  return (
    <ChartTooltip anchor={anchor} testId="time-series-tooltip">
      <div className="shrink-0 truncate font-medium tabular-nums">{heading}</div>
      <div className="min-h-0 overflow-hidden">
        {rows.map(({ key, label, measurement, time, ...glyph }) => (
          <div
            key={key}
            data-testid="time-series-tooltip-row"
            className="flex items-center gap-1.5"
          >
            <SeriesGlyph {...glyph} />
            <div className="flex min-w-0 flex-wrap gap-x-1.5">
              <span className="line-clamp-2 min-w-0 break-words">{label}</span>
              {time && <span className="truncate tabular-nums text-base-content/80">{time}</span>}
            </div>
            <span className="ml-auto line-clamp-2 max-w-1/2 shrink-0 pl-2 text-right tabular-nums">
              {measurement}
            </span>
          </div>
        ))}
      </div>
      {omitted > 0 && (
        <div className="shrink-0 truncate text-base-content/80">{`+${omitted} more`}</div>
      )}
    </ChartTooltip>
  );
}
