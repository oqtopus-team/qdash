import { ChipRendererSwitch } from "@/components/canvas/ChipRendererSwitch";
import { useChipGridRenderer } from "@/hooks/useChipGridRenderer";

import { CouplingGrid } from "./CouplingGrid";
import { CouplingTaskCanvas } from "./CouplingTaskCanvas";
import { QubitGrid, type QubitGridProps } from "./QubitGrid";
import { QubitTaskCanvas } from "./QubitTaskCanvas";

interface ChipGridRendererSwitchProps extends QubitGridProps {
  target: "1q" | "2q";
}

/**
 * The Chip page's qubit or coupling grid with the `Grid` / `Canvas (Beta)` switch. The DOM
 * grids stay the default; the choice is shared with the Metrics page.
 */
export function ChipGridRendererSwitch({ target, ...props }: ChipGridRendererSwitchProps) {
  const [renderer, setRenderer] = useChipGridRenderer();
  const isCanvas = renderer === "canvas";

  return (
    <>
      <ChipRendererSwitch
        ariaLabel={target === "1q" ? "Qubit chip renderer" : "Coupling chip renderer"}
        className="mt-2"
        value={renderer}
        onValueChange={setRenderer}
      />
      {target === "1q" ? (
        isCanvas ? (
          <QubitTaskCanvas {...props} />
        ) : (
          <QubitGrid {...props} />
        )
      ) : isCanvas ? (
        <CouplingTaskCanvas {...props} />
      ) : (
        <CouplingGrid {...props} />
      )}
    </>
  );
}
