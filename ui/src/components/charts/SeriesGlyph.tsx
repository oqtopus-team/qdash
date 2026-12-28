import type { TimeSeriesMarker } from "@/components/charts/timeSeries";

interface SeriesGlyphProps {
  color: string;
  dashed: boolean;
  marker: TimeSeriesMarker;
  className?: string;
}

/** Line and marker sample that ties a legend or tooltip row to its curve. */
export function SeriesGlyph({ color, dashed, marker, className = "" }: SeriesGlyphProps) {
  return (
    <svg
      viewBox="0 0 20 10"
      aria-hidden="true"
      data-marker={marker}
      className={`h-2.5 w-5 shrink-0 ${className}`}
      style={{ color }}
    >
      <path
        d="M0 5h20"
        stroke="currentColor"
        strokeWidth="2"
        strokeDasharray={dashed ? "4 4" : undefined}
      />
      {marker === "circle" ? (
        <circle cx="10" cy="5" r="3.5" fill="currentColor" />
      ) : (
        <path d="M10 0.5 14.5 5 10 9.5 5.5 5Z" fill="currentColor" />
      )}
    </svg>
  );
}
