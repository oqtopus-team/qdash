import { ChartTooltip } from "@/components/charts/ChartTooltip";

interface CdfTooltipRow {
  id: string;
  label: string;
  color: string;
  percent: number;
}

interface CdfTooltipProps {
  /** Crosshair position in px from the left edge of the positioned parent. */
  anchor: number;
  /** Hovered value with its unit. */
  heading: string;
  rows: readonly CdfTooltipRow[];
}

/** Percentage each series holds at the hovered value. */
export function CdfTooltip({ anchor, heading, rows }: CdfTooltipProps) {
  return (
    <ChartTooltip anchor={anchor} testId="cdf-tooltip">
      <div className="flex flex-wrap justify-between gap-x-4">
        <span className="font-medium tabular-nums">{heading}</span>
        <span className="text-base-content/80">Cumulative %</span>
      </div>
      {rows.map(({ id, label, color, percent }) => (
        <div key={id} className="flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className="w-3 shrink-0 border-t-2"
            style={{ borderColor: color }}
          />
          <span className="min-w-0 break-words">{label}</span>
          <span className="ml-auto shrink-0 pl-4 tabular-nums">{percent.toFixed(1)}%</span>
        </div>
      ))}
    </ChartTooltip>
  );
}
