import { useMemo } from "react";

import type { BuiltInEdge } from "@xyflow/react";

import { EDGE_COLOR } from "./ExecutionDagNodes";
import { type DagNodeSize, layoutDagTopology } from "./executionDagLayout";

const EDGE_STYLE = { stroke: EDGE_COLOR, strokeWidth: 2 };
/**
 * A wrapped chain's edge leaves the end of one row and turns back to the start of the next: it
 * steps further out of the cards and rounds its turns, so it clears them on its way across.
 */
const EDGE_PATH_OPTIONS = { borderRadius: 12, offset: 28 };

/**
 * The positions and edges of a graph, laid out again only when a node or an edge comes or goes. A
 * poll that changes only statuses, counts or times leaves every node where it is.
 */
export function useStableDagLayout(topologyKey: string, size: DagNodeSize) {
  return useMemo(() => {
    const { positions, edges } = layoutDagTopology(topologyKey, size);
    return {
      positionOf: (id: string) => positions.get(id) ?? { x: 0, y: 0 },
      edges: edges.map(({ source, target }): BuiltInEdge => ({
        id: `${source}->${target}`,
        source,
        target,
        type: "smoothstep",
        pathOptions: EDGE_PATH_OPTIONS,
        style: EDGE_STYLE,
      })),
    };
  }, [topologyKey, size]);
}
