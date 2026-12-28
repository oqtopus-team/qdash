import { memo } from "react";

import { LegendToggle } from "@/components/charts/LegendToggle";
import { SeriesGlyph } from "@/components/charts/SeriesGlyph";
import type { TimeSeriesMarker } from "@/components/charts/timeSeries";

interface TimeSeriesLegendItem {
  id: string;
  label: string;
  color: string;
  dashed: boolean;
  marker: TimeSeriesMarker;
}

interface TimeSeriesLegendProps {
  items: readonly TimeSeriesLegendItem[];
  hiddenIds: ReadonlySet<string>;
  onToggle: (id: string) => void;
  onIsolate: (id: string) => void;
}

/**
 * One toggle per series. The list scrolls past a few rows, so a chart of every qubit keeps its
 * plot area. Memoized because the chart renders on every pointer move.
 */
export const TimeSeriesLegend = memo(function TimeSeriesLegend({
  items,
  hiddenIds,
  onToggle,
  onIsolate,
}: TimeSeriesLegendProps) {
  return (
    <ul className="flex max-h-24 shrink-0 flex-wrap justify-center gap-x-2 overflow-y-auto px-2 pt-1">
      {items.map(({ id, label, ...glyph }) => {
        const visible = !hiddenIds.has(id);
        return (
          <li key={id} className="max-w-full">
            <LegendToggle id={id} visible={visible} onToggle={onToggle} onIsolate={onIsolate}>
              <span className="flex min-w-0 items-center gap-1.5 text-left">
                <SeriesGlyph {...glyph} className={visible ? "" : "opacity-30"} />
                <span className={`min-w-0 break-words ${visible ? "" : "line-through"}`}>
                  {label}
                </span>
              </span>
            </LegendToggle>
          </li>
        );
      })}
    </ul>
  );
});
