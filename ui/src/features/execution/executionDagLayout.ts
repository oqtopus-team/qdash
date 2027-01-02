import dagre from "dagre";

interface DagEdge {
  source: string;
  target: string;
}

interface DagTopology {
  nodeIds: string[];
  edges: DagEdge[];
}

/** The Start and End dots a laid-out graph can be framed with. */
export interface DagTerminalSize {
  width: number;
  height: number;
  /** Space between a dot and the nearest node. */
  gap: number;
}

export interface DagNodeSize {
  width: number;
  height: number;
  /** Space between a node and the next one to its right; 200 unless given. */
  rankGap?: number;
  /** Lay a long chain of nodes out in two rows instead of one, so it fits a screen. */
  wrapChains?: boolean;
  /** Frame the graph with a Start dot before its roots and an End dot after its leaves. */
  terminals?: DagTerminalSize;
}

interface DagLayout {
  /** Top-left corner of every node by its ID. */
  positions: ReadonlyMap<string, { x: number; y: number }>;
  edges: readonly DagEdge[];
}

export const DAG_START_ID = "terminal:start";
export const DAG_END_ID = "terminal:end";

/** A chain of at least this many nodes wraps into two rows. */
const CHAIN_WRAP_MIN_NODES = 6;
const CHAIN_COLUMN_GAP = 36;
/** Room for the edge that turns back from the end of the first row to the start of the second. */
const CHAIN_ROW_GAP = 68;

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

/** The nodes in order when every node follows exactly one other, from one root; else null. */
function linearChain({ nodeIds, edges }: DagTopology): string[] | null {
  if (edges.length !== nodeIds.length - 1) return null;
  const next = new Map<string, string>();
  const followers = new Set<string>();
  for (const { source, target } of edges) {
    if (next.has(source) || followers.has(target)) return null;
    next.set(source, target);
    followers.add(target);
  }
  const roots = nodeIds.filter((id) => !followers.has(id));
  if (roots.length !== 1) return null;
  const chain = [roots[0]];
  for (let id = next.get(roots[0]); id !== undefined; id = next.get(id)) chain.push(id);
  return chain.length === nodeIds.length ? chain : null;
}

/** Two rows read left to right, the first one longer when the count is odd. */
function layoutWrappedChain(
  chain: readonly string[],
  { width, height }: DagNodeSize,
): Map<string, { x: number; y: number }> {
  const columns = Math.ceil(chain.length / 2);
  return new Map(
    chain.map((id, index) => [
      id,
      {
        x: (index % columns) * (width + CHAIN_COLUMN_GAP),
        y: Math.floor(index / columns) * (height + CHAIN_ROW_GAP),
      },
    ]),
  );
}

/**
 * Dagre keeps its nodes in plain objects, where an ID such as `constructor` finds what every
 * object inherits, so it only ever sees the positions of the IDs.
 */
function layoutWithDagre(
  { nodeIds, edges }: DagTopology,
  { width, height, rankGap = 200 }: DagNodeSize,
): Map<string, { x: number; y: number }> {
  const dagreIds = new Map(nodeIds.map((id, index) => [id, `n${index}`]));
  const graph = new dagre.graphlib.Graph();
  graph.setDefaultEdgeLabel(() => ({}));
  graph.setGraph({ rankdir: "LR", nodesep: 80, ranksep: rankGap, ranker: "network-simplex" });
  for (const dagreId of dagreIds.values()) graph.setNode(dagreId, { width, height });
  for (const { source, target } of edges) {
    graph.setEdge(dagreIds.get(source)!, dagreIds.get(target)!);
  }
  dagre.layout(graph);
  return new Map(
    Array.from(dagreIds, ([id, dagreId]) => {
      const { x, y } = graph.node(dagreId);
      return [id, { x: x - width / 2, y: y - height / 2 }];
    }),
  );
}

const average = (values: number[]) => values.reduce((sum, value) => sum + value, 0) / values.length;

/**
 * Adds a Start dot left of the whole graph, level with its roots, and an End dot right of it,
 * level with its leaves, each joined to them.
 */
function addTerminals(
  { nodeIds, edges }: DagTopology,
  positions: Map<string, { x: number; y: number }>,
  { width, height }: DagNodeSize,
  terminal: DagTerminalSize,
): DagEdge[] {
  const sources = new Set(edges.map(({ source }) => source));
  const targets = new Set(edges.map(({ target }) => target));
  const roots = nodeIds.filter((id) => !targets.has(id));
  const leaves = nodeIds.filter((id) => !sources.has(id));
  const placed = [...positions.values()];
  const centerY = (ids: string[]) =>
    average(ids.map((id) => positions.get(id)!.y + height / 2)) - terminal.height / 2;
  positions.set(DAG_START_ID, {
    x: Math.min(...placed.map(({ x }) => x)) - terminal.gap - terminal.width,
    y: centerY(roots),
  });
  positions.set(DAG_END_ID, {
    x: Math.max(...placed.map(({ x }) => x)) + width + terminal.gap,
    y: centerY(leaves),
  });
  return [
    ...roots.map((target) => ({ source: DAG_START_ID, target })),
    ...leaves.map((source) => ({ source, target: DAG_END_ID })),
  ];
}

/**
 * Places the nodes of a `dagTopologyKey` left to right, all of one size: a long chain in two rows
 * when asked, anything else with Dagre. The terminals, when asked for, frame the result.
 */
export function layoutDagTopology(topologyKey: string, size: DagNodeSize): DagLayout {
  const topology = JSON.parse(topologyKey) as DagTopology;
  if (topology.nodeIds.length === 0) return { positions: new Map(), edges: topology.edges };
  const chain = size.wrapChains ? linearChain(topology) : null;
  const positions =
    chain && chain.length >= CHAIN_WRAP_MIN_NODES
      ? layoutWrappedChain(chain, size)
      : layoutWithDagre(topology, size);
  const terminalEdges = size.terminals
    ? addTerminals(topology, positions, size, size.terminals)
    : [];
  return { positions, edges: [...topology.edges, ...terminalEdges] };
}
