import dagre from "dagre";

interface DagEdge {
  source: string;
  target: string;
}

interface DagTopology {
  nodeIds: string[];
  edges: DagEdge[];
}

export interface DagNodeSize {
  width: number;
  height: number;
  /** Space between a node and the next one to its right; 200 unless given. */
  rankGap?: number;
}

interface DagLayout {
  /** Top-left corner of every node by its ID. */
  positions: ReadonlyMap<string, { x: number; y: number }>;
  edges: readonly DagEdge[];
}

const compareText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/**
 * The nodes and edges of a graph as one string, equal for graphs of the same structure in whatever
 * order they were listed. A poll that only changes statuses, counts or times keeps the key, so a
 * layout memoized on it is not computed again and no node moves.
 */
export function dagTopologyKey(nodeIds: readonly string[], edges: readonly DagEdge[]): string {
  const known = new Set(nodeIds);
  const topology: DagTopology = {
    nodeIds: [...known].sort(compareText),
    // An edge to a node that is not drawn would make Dagre add a node without a size.
    edges: edges
      .filter(({ source, target }) => known.has(source) && known.has(target))
      .map(({ source, target }) => ({ source, target }))
      .sort((a, b) => compareText(a.source, b.source) || compareText(a.target, b.target)),
  };
  return JSON.stringify(topology);
}

/**
 * Places the nodes of a `dagTopologyKey` left to right with Dagre, all of one size. Dagre keeps its
 * nodes in plain objects, where an ID such as `constructor` finds what every object inherits, so it
 * only ever sees the positions of the IDs.
 */
export function layoutDagTopology(
  topologyKey: string,
  { width, height, rankGap = 200 }: DagNodeSize,
): DagLayout {
  const { nodeIds, edges } = JSON.parse(topologyKey) as DagTopology;
  if (nodeIds.length === 0) return { positions: new Map(), edges };
  const dagreIds = new Map(nodeIds.map((id, index) => [id, `n${index}`]));
  const graph = new dagre.graphlib.Graph();
  graph.setDefaultEdgeLabel(() => ({}));
  graph.setGraph({ rankdir: "LR", nodesep: 80, ranksep: rankGap, ranker: "network-simplex" });
  for (const dagreId of dagreIds.values()) graph.setNode(dagreId, { width, height });
  for (const { source, target } of edges) {
    graph.setEdge(dagreIds.get(source)!, dagreIds.get(target)!);
  }
  dagre.layout(graph);
  return {
    positions: new Map(
      Array.from(dagreIds, ([id, dagreId]) => {
        const { x, y } = graph.node(dagreId);
        return [id, { x: x - width / 2, y: y - height / 2 }];
      }),
    ),
    edges,
  };
}
