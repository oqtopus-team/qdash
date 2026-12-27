import { useLayoutEffect, useRef } from "react";

/** Distance in px between the crosshair and the tooltip, and from the top of the chart. */
const GAP = 8;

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

const clamp = (value: number, max: number) => Math.max(0, Math.min(value, max));

/** Readout beside the crosshair, kept inside its positioned parent whatever its content. */
export function CdfTooltip({ anchor, heading, rows }: CdfTooltipProps) {
  const ref = useRef<HTMLDivElement>(null);

  // Runs after every render, because the text decides the size. Setting the style directly
  // places the tooltip before paint without a second render.
  useLayoutEffect(() => {
    const element = ref.current;
    const parent = element?.parentElement;
    if (!element || !parent) return;
    const right = anchor + GAP;
    const fitsRight = right + element.offsetWidth <= parent.clientWidth;
    const left = fitsRight ? right : anchor - GAP - element.offsetWidth;
    element.style.left = `${clamp(left, parent.clientWidth - element.offsetWidth)}px`;
    element.style.top = `${clamp(GAP, parent.clientHeight - element.offsetHeight)}px`;
  });

  return (
    <div
      ref={ref}
      data-testid="cdf-tooltip"
      className="pointer-events-none absolute z-10 max-h-full w-max max-w-[min(100%,20rem)] overflow-hidden rounded-box border border-base-300 bg-base-100 px-2 py-1.5 text-xs text-base-content shadow-sm"
    >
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
    </div>
  );
}
