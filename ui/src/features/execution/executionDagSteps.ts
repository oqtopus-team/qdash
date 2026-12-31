import type { ExecutionGraphEdge, ExecutionGraphNode } from "@/schemas";

/** The calls of one step, summed up so that they can be drawn as one node. */
export interface DagStep {
  stepId: string;
  /** ID of the node drawn while the step is collapsed; no call's node has it. */
  nodeId: string;
  nodes: ExecutionGraphNode[];
}

/** Statuses a collapsed step takes from its calls, the one to look at first ahead. */
const STATUS_PRECEDENCE = ["running", "failed", "scheduled", "cancelled", "completed"];

/** The steps of a graph in the order they appear; a call without a step is in none. */
export function dagSteps(nodes: readonly ExecutionGraphNode[]): DagStep[] {
  const steps = new Map<string, DagStep>();
  for (const node of nodes) {
    if (!node.step_id) continue;
    const step = steps.get(node.step_id);
    if (step) step.nodes.push(node);
    else {
      const nodeId = JSON.stringify(["step", node.step_id]);
      steps.set(node.step_id, { stepId: node.step_id, nodeId, nodes: [node] });
    }
  }
  return [...steps.values()];
}

/** What a collapsed step's node shows: the task counts of its calls, added up. */
export interface DagStepSummary {
  stepId: string;
  callCount: number;
  status: string;
  total: number;
  completed: number;
  running: number;
  failed: number;
  skipped: number;
  cancelled: number;
  warnings: number;
}

export function summarizeDagStep({ stepId, nodes }: DagStep): DagStepSummary {
  const sum = (of: (node: ExecutionGraphNode) => number) =>
    nodes.reduce((total, node) => total + of(node), 0);
  const statuses = new Set(nodes.map(({ status }) => status));
  return {
    stepId,
    callCount: nodes.length,
    status: STATUS_PRECEDENCE.find((status) => statuses.has(status)) ?? nodes[0]?.status ?? "",
    total: sum((node) => node.total),
    completed: sum((node) => node.completed),
    running: sum((node) => node.running),
    failed: sum((node) => node.failed),
    skipped: sum((node) => node.skipped ?? 0),
    cancelled: sum((node) => node.cancelled),
    warnings: sum((node) => node.warning_count),
  };
}

/**
 * The edges left once each collapsed step is one node: they lead to and from that node, once per
 * pair, and those between two calls of one collapsed step are gone.
 */
export function collapsedEdges(
  edges: readonly ExecutionGraphEdge[],
  collapsed: readonly DagStep[],
): { source: string; target: string }[] {
  const drawnAs = new Map(
    collapsed.flatMap(({ nodeId, nodes }) => nodes.map((node) => [node.node_id, nodeId] as const)),
  );
  const drawn = new Map<string, { source: string; target: string }>();
  for (const edge of edges) {
    const source = drawnAs.get(edge.source) ?? edge.source;
    const target = drawnAs.get(edge.target) ?? edge.target;
    if (source !== target) drawn.set(JSON.stringify([source, target]), { source, target });
  }
  return [...drawn.values()];
}
