import { useMemo } from "react";

import type { Edge } from "@xyflow/react";

import { EDGE_COLOR } from "./ExecutionDagNodes";
import { type DagNodeSize, layoutDagTopology } from "./executionDagLayout";

const EDGE_STYLE = { stroke: EDGE_COLOR, strokeWidth: 2 };

/**
 * The positions and edges of a graph, laid out again only when a node or an edge comes or goes. A
 * poll that changes only statuses, counts or times leaves every node where it is.
 */
export function useStableDagLayout(topologyKey: string, size: DagNodeSize) {
  return useMemo(() => {
    const { positions, edges } = layoutDagTopology(topologyKey, size);
    return {
      positionOf: (id: string) => positions.get(id) ?? { x: 0, y: 0 },
      edges: edges.map(({ source, target }): Edge => ({
        id: `${source}->${target}`,
        source,
        target,
        type: "smoothstep",
        style: EDGE_STYLE,
      })),
    };
  }, [topologyKey, size]);
}
