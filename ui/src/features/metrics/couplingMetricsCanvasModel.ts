import { useMemo } from "react";

import {
  couplingItems,
  couplingPairKey,
  pairsFromCouplingIds,
  placeCouplings,
  resolveChipCanvasSearch,
  type CanvasCoupling,
} from "@/components/canvas/chipCanvasCouplings";
import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import type { ChipCanvasJumpTarget } from "@/components/canvas/ChipCanvasViewport";
import { useChipCanvasLayout, type ChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import { pickColor } from "@/lib/utils/color-scale";

import type { CouplingMetricsGridProps, MetricValue } from "./CouplingMetricsGrid";

interface CouplingMetricCell extends CanvasCoupling {
  metric: MetricValue | null;
  /** Color-scale fill, or null without a value. */
  fill: string | null;
}

export interface CouplingMetricsModel extends ChipCanvasLayout {
  couplings: CouplingMetricCell[];
  byId: Map<string, CouplingMetricCell>;
  /** Displayed coupling ID of each unordered pair, for keeping a selection across directions. */
  idByPair: Map<string, string>;
  items: ChipCanvasItem[];
}

const NO_QIDS: string[] = [];
/** Badge size as a fraction of a cell, as on `CouplingMetricsGrid` (0.75 x 0.5). */
export const COUPLING_BADGE_HALF_WIDTH = 0.375;
export const COUPLING_BADGE_HALF_HEIGHT = 0.25;

type ModelInput = Pick<
  CouplingMetricsGridProps,
  "metricData" | "colorScale" | "gridSize" | "topologyId"
>;

/**
 * Place every topology coupling (or, without topology couplings, every pair in the data) at
 * its midpoint in the chosen direction, colored by the grid's scale.
 */
export function useCouplingMetricsModel(
  { metricData, colorScale, gridSize = 8, topologyId }: ModelInput,
  reversed: boolean,
): CouplingMetricsModel {
  const layout = useChipCanvasLayout(topologyId, gridSize, NO_QIDS);

  return useMemo(() => {
    const data = metricData ?? {};
    const values = Object.values(data)
      .map((m) => m.value)
      .filter((v): v is number => v !== null && v !== undefined);
    // A zero min and max means "fit the data".
    const useAuto = colorScale.min === 0 && colorScale.max === 0;
    const min = useAuto ? Math.min(...values) : colorScale.min;
    const max = useAuto ? Math.max(...values) : colorScale.max;

    const pairs = layout.topologyCouplings ?? pairsFromCouplingIds(Object.keys(data));
    const couplings = placeCouplings(pairs, reversed, layout.positionOf).map((coupling) => {
      const metric = data[coupling.id] ?? null;
      const value = metric?.value ?? null;
      return {
        ...coupling,
        metric,
        fill:
          value !== null && values.length > 0
            ? pickColor(value, min, max, colorScale.colors)
            : null,
      };
    });
    return {
      ...layout,
      couplings,
      byId: new Map(couplings.map((coupling) => [coupling.id, coupling])),
      idByPair: new Map(couplings.map((c) => [couplingPairKey(c.source, c.target), c.id])),
      items: couplingItems(couplings, COUPLING_BADGE_HALF_WIDTH, COUPLING_BADGE_HALF_HEIGHT),
    };
  }, [layout, metricData, colorScale, reversed]);
}

/** `0-1`, `1-0`, or `Q0-Q1` selects a coupling; `Q12` frames a qubit; `MUX 3` frames a MUX. */
export function resolveCouplingSearch(
  query: string,
  model: CouplingMetricsModel,
): ChipCanvasJumpTarget | null {
  return resolveChipCanvasSearch(query, {
    muxGroups: model.muxGroups,
    qubitCell: (qid) => {
      const index = model.qidAt.indexOf(String(qid));
      return index === -1 ? null : { row: Math.floor(index / model.cols), col: index % model.cols };
    },
    couplingItem: (a, b) => model.idByPair.get(couplingPairKey(a, b)) ?? null,
  });
}
