import { useLayoutEffect, useRef, type ReactNode } from "react";

/** Distance in px between the crosshair and the tooltip, and from the top of the chart. */
const GAP = 8;

interface ChartTooltipProps {
  /** Crosshair position in px from the left edge of the positioned parent. */
  anchor: number;
  testId: string;
  children: ReactNode;
}

const clamp = (value: number, max: number) => Math.max(0, Math.min(value, max));

/** Box beside the crosshair, kept inside its positioned parent whatever its content. */
export function ChartTooltip({ anchor, testId, children }: ChartTooltipProps) {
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
      data-testid={testId}
      className="pointer-events-none absolute z-10 flex max-h-full w-max max-w-[min(100%,20rem)] flex-col overflow-hidden rounded-box border border-base-300 bg-base-100 px-2 py-1.5 text-xs text-base-content shadow-sm"
    >
      {children}
    </div>
  );
}
