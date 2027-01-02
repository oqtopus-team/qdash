import { useMemo } from "react";

import type { Edge, Node } from "@xyflow/react";

import type { WorkflowOverviewEdge, WorkflowRunOverview } from "@/schemas";

import {
  EDGE_COLOR,
  PLANNED_STEP_NODE_SIZE,
  PLANNED_STEP_NODE_TYPE,
  type PlannedStepNodeData,
  SEGMENT_FRAME_NODE_TYPE,
  type SegmentFrameNodeData,
} from "./ExecutionDagNodes";
import { dagTopologyKey } from "./executionDagLayout";
import { useStableDagLayout } from "./useStableDagLayout";
import { isBarrier } from "./workflowOverview";

/** The whole workflow of the run an execution belongs to, and links to its other executions. */
export interface PlannedWorkflow {
  overview: WorkflowRunOverview;
  executionHref: (executionId: string) => string;
}

/** Space a segment's outline leaves around its steps, with room for its title above them. */
const FRAME_PADDING = { x: 24, top: 36, bottom: 20 };

/** Steps follow one another in a long row, so they sit closer than the calls of a graph. */
const PLANNED_LAYOUT = { ...PLANNED_STEP_NODE_SIZE, rankGap: 96 };

const GLOBAL_EDGE_STYLE = { stroke: EDGE_COLOR, strokeWidth: 3 };
const PER_TARGET_EDGE_STYLE = { stroke: EDGE_COLOR, strokeWidth: 2, strokeDasharray: "6 5" };
/** A filter reads the step the line comes from. */
const CONDITIONAL_EDGE_STYLE = {
  stroke: "var(--color-info)",
  strokeWidth: 3,
  strokeDasharray: "1 6",
  strokeLinecap: "round" as const,
};
/** Nothing is drawn where a boundary splits two segments, so the line says why it is solid. */
const BOUNDARY_EDGE_LABELS: Partial<Record<WorkflowOverviewEdge["reason"], string>> = {
  planning: "Planning",
  policy: "Policy",
};
const BOUNDARY_EDGE_LABEL_STYLE = {
  labelStyle: { fill: "var(--color-base-content)", fontSize: 11 },
  labelBgStyle: { fill: "var(--color-base-100)" },
};

const NO_WORKFLOW: WorkflowRunOverview = { segments: [], edges: [] };

/**
 * Whether an edge says which step comes next. The step a filter reads may lie further back; a line
 * from there would run through the steps between, so the filter's node names it instead.
 */
const isOrder = ({ reason }: WorkflowOverviewEdge) => reason !== "conditional";

const edgeId = ({ from_key, to_key }: WorkflowOverviewEdge) => `${from_key}->${to_key}`;

/** The run's planned steps as nodes in their segments' outlines, and the order between them. */
export function usePlannedWorkflow(planned: PlannedWorkflow | null, executionId: string) {
  const overview = planned?.overview ?? NO_WORKFLOW;
  const executionHref = planned?.executionHref;
  const topologyKey = useMemo(
    () =>
      dagTopologyKey(
        overview.segments.flatMap(({ steps }) => steps.map(({ key }) => key)),
        overview.edges
          .filter(isOrder)
          .map(({ from_key, to_key }) => ({ source: from_key, target: to_key })),
      ),
    [overview],
  );
  const layout = useStableDagLayout(topologyKey, PLANNED_LAYOUT);

  const edges = useMemo((): Edge[] => {
    const orders = new Map(
      overview.edges.filter(isOrder).map((edge) => [edgeId(edge), edge] as const),
    );
    const conditional = new Set(overview.edges.filter((edge) => !isOrder(edge)).map(edgeId));
    return layout.edges.map((edge) => {
      const order = orders.get(edge.id);
      if (order?.is_global_barrier) {
        const label = BOUNDARY_EDGE_LABELS[order.reason];
        return {
          ...edge,
          style: GLOBAL_EDGE_STYLE,
          ...(label ? { label, ...BOUNDARY_EDGE_LABEL_STYLE } : {}),
        };
      }
      return {
        ...edge,
        style: conditional.has(edge.id) ? CONDITIONAL_EDGE_STYLE : PER_TARGET_EDGE_STYLE,
      };
    });
  }, [overview, layout]);

  const nodes = useMemo((): Node[] => {
    const frames = overview.segments
      .filter((segment) => !isBarrier(segment))
      .map((segment): Node<SegmentFrameNodeData> => {
        const positions = segment.steps.map(({ key }) => layout.positionOf(key));
        const left = Math.min(...positions.map(({ x }) => x));
        const right = Math.max(...positions.map(({ x }) => x)) + PLANNED_STEP_NODE_SIZE.width;
        const top = Math.min(...positions.map(({ y }) => y));
        const bottom = Math.max(...positions.map(({ y }) => y)) + PLANNED_STEP_NODE_SIZE.height;
        return {
          id: JSON.stringify(["segment", segment.segment_id]),
          type: SEGMENT_FRAME_NODE_TYPE,
          position: { x: left - FRAME_PADDING.x, y: top - FRAME_PADDING.top },
          width: right - left + 2 * FRAME_PADDING.x,
          height: bottom - top + FRAME_PADDING.top + FRAME_PADDING.bottom,
          data: { segment },
          // Behind the edges, and transparent to the pointer so dragging on it pans the canvas.
          zIndex: -1,
          focusable: false,
          style: { pointerEvents: "none" },
        };
      });
    const steps = overview.segments.flatMap((segment) =>
      segment.steps.map((step): Node<PlannedStepNodeData> => {
        const isCurrent = segment.execution_id === executionId;
        return {
          id: step.key,
          type: PLANNED_STEP_NODE_TYPE,
          position: layout.positionOf(step.key),
          data: {
            step,
            segment,
            isCurrent,
            href:
              segment.execution_id && !isCurrent
                ? (executionHref?.(segment.execution_id) ?? null)
                : null,
          },
          ...PLANNED_STEP_NODE_SIZE,
        };
      }),
    );
    return [...frames, ...steps];
  }, [overview, layout, executionId, executionHref]);

  const runningNodeIds = overview.segments.flatMap(({ steps }) =>
    steps.filter(({ status }) => status === "running").map(({ key }) => key),
  );
  // The row is too long to read at once: it opens on this execution, with what comes before and after.
  const current = overview.segments.findIndex(({ execution_id }) => execution_id === executionId);
  const openingNodeIds =
    current < 0
      ? null
      : overview.segments
          .slice(Math.max(current - 1, 0), current + 2)
          .filter(({ call_index }) => call_index === overview.segments[current].call_index)
          .flatMap(({ steps }) => steps.map(({ key }) => key));
  return { nodes, edges, runningNodeIds, openingNodeIds };
}
