import { ArrowRightLeft } from "lucide-react";

interface CouplingDirectionToggleProps {
  reversed: boolean;
  onToggle: () => void;
}

/** Forward/Reverse coupling direction button, as on the coupling grids. */
export function CouplingDirectionToggle({ reversed, onToggle }: CouplingDirectionToggleProps) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={reversed}
      className={`btn btn-sm ${reversed ? "btn-secondary" : "btn-outline"}`}
      title={reversed ? "Showing reverse direction" : "Showing forward direction"}
    >
      <ArrowRightLeft data-icon="inline-start" aria-hidden="true" />
      <span className="text-xs">{reversed ? "Reverse" : "Forward"}</span>
    </button>
  );
}
