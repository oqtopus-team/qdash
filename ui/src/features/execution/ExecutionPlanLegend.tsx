import type { CanvasItemMark } from "@/components/canvas/itemMarksDraw";

import type { TargetPlanEntities } from "./executionTargetPlan";

interface ExecutionPlanLegendProps {
  plan: TargetPlanEntities;
  /** What the canvas draws for the plan, by entity. */
  marks: ReadonlyMap<string, CanvasItemMark>;
  isCouplingMode: boolean;
  shown: boolean;
  onShownChange?: (shown: boolean) => void;
}

const LEGEND: { mark: CanvasItemMark; label: string; swatch: string }[] = [
  { mark: "failed", label: "failed", swatch: "border-2 border-error" },
  { mark: "awaiting", label: "without a result", swatch: "border-2 border-info" },
  { mark: "excluded", label: "excluded", swatch: "border border-dashed border-base-content/60" },
];

/** Turns the target plan on the canvas on and off, and explains what it marks. */
export function ExecutionPlanLegend({
  plan,
  marks,
  isCouplingMode,
  shown,
  onShownChange,
}: ExecutionPlanLegendProps) {
  const counts = new Map<CanvasItemMark, number>();
  for (const mark of marks.values()) counts.set(mark, (counts.get(mark) ?? 0) + 1);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
      <label className="choice-field font-medium">
        <input
          type="checkbox"
          className="toggle toggle-primary toggle-sm"
          checked={shown}
          onChange={(event) => onShownChange?.(event.target.checked)}
        />
        Show target plan
      </label>
      {shown && (
        <ul
          aria-label="Target plan legend"
          className="flex flex-wrap items-center gap-x-4 gap-y-1 tabular-nums text-base-content/70"
        >
          <li>
            {plan.selected.size} {isCouplingMode ? "couplings" : "qubits"} selected
          </li>
          {LEGEND.map(({ mark, label, swatch }) => {
            const count = counts.get(mark);
            return count ? (
              <li key={mark} className="flex items-center gap-1.5">
                <span aria-hidden="true" className={`size-3 rounded-sm ${swatch}`} />
                {count} {label}
              </li>
            ) : null;
          })}
        </ul>
      )}
    </div>
  );
}
