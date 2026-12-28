import { ViewSwitch } from "@/components/ui/ViewSwitch";
import type { ChipGridRenderer } from "@/hooks/useChipGridRenderer";

const RENDERER_ITEMS = [
  { value: "canvas", label: "Canvas" },
  { value: "grid", label: "Grid" },
] as const;

interface ChipRendererSwitchProps {
  value: ChipGridRenderer;
  onValueChange: (renderer: ChipGridRenderer) => void;
  /** Accessible name, for example "Qubit chip renderer". */
  ariaLabel: string;
  className?: string;
}

/** `Canvas` / `Grid` switch above a chip grid. */
export function ChipRendererSwitch({
  value,
  onValueChange,
  ariaLabel,
  className = "",
}: ChipRendererSwitchProps) {
  return (
    <ViewSwitch
      ariaLabel={ariaLabel}
      size="sm"
      className={className}
      value={value}
      onValueChange={onValueChange}
      items={RENDERER_ITEMS}
    />
  );
}
