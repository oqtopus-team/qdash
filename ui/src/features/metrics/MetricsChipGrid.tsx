import { ChipRendererSwitch } from "@/components/canvas/ChipRendererSwitch";
import { useChipGridRenderer } from "@/hooks/useChipGridRenderer";

import { CouplingMetricsCanvas } from "./CouplingMetricsCanvas";
import { CouplingMetricsGrid } from "./CouplingMetricsGrid";
import { QubitMetricsCanvas } from "./QubitMetricsCanvas";
import { QubitMetricsGrid, type QubitMetricsGridProps } from "./QubitMetricsGrid";

interface MetricsChipGridProps extends QubitMetricsGridProps {
  metricType: "qubit" | "coupling";
}

/**
 * The metric's chip view with the `Grid` / `Canvas (Beta)` switch. The DOM grids stay the
 * default; the choice is shared with the Chip page.
 */
export function MetricsChipGrid({ metricType, ...props }: MetricsChipGridProps) {
  const [renderer, setRenderer] = useChipGridRenderer();
  const isCanvas = renderer === "canvas";

  return (
    <>
      <ChipRendererSwitch
        ariaLabel={metricType === "qubit" ? "Qubit chip renderer" : "Coupling chip renderer"}
        className="mt-2"
        value={renderer}
        onValueChange={setRenderer}
      />
      {metricType === "qubit" ? (
        isCanvas ? (
          <QubitMetricsCanvas {...props} />
        ) : (
          <QubitMetricsGrid {...props} />
        )
      ) : isCanvas ? (
        <CouplingMetricsCanvas {...props} />
      ) : (
        <CouplingMetricsGrid {...props} />
      )}
    </>
  );
}
