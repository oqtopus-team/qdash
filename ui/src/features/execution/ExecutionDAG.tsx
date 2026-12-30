import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";

import {
  ReactFlow,
  Background,
  Controls,
  ControlButton,
  Handle,
  Position,
  ReactFlowProvider,
  Panel,
  MarkerType,
  useReactFlow,
} from "@xyflow/react";
import dagre from "dagre";
import { Boxes, Lock, LockOpen, TriangleAlert, Workflow } from "lucide-react";

import type { Node, Edge, NodeProps, NodeTypes } from "@xyflow/react";

import type { TaskWarning } from "@/schemas";

import { TaskResultPreviewSidebar } from "@/features/task-results/TaskResultPreviewSidebar";
import {
  GridFullscreenButton,
  gridFullscreenPanelClass,
} from "@/components/ui/GridFullscreenButton";
import { TaskWarningsBadge } from "@/components/ui/TaskWarnings";
import { useEscapeLayer, useFullscreenPanel } from "@/hooks/useFullscreenPanel";
import { formatDateTime } from "@/lib/utils/datetime";
import "@xyflow/react/dist/style.css";

import { ExecutionDAGGroupPanel } from "./ExecutionDAGGroupPanel";
import {
  groupExecutionTasks,
  type ExecutionDagTask,
  type ExecutionTaskGroup,
} from "./executionDagGroups";

const FIT_VIEW_OPTIONS = { padding: 0.05, minZoom: 0.1, maxZoom: 1.5 };
/** Matches the sidebar's slide and the canvas margin transition (Tailwind `duration-300`). */
const PREVIEW_TRANSITION_MS = 300;

/** Above this many tasks the graph opens grouped by planned call. */
const AUTO_GROUP_THRESHOLD = 60;
/**
 * Dagre lays out the individual view in superlinear time and React Flow then renders every node,
 * which freezes the page for executions of a thousand qubits. Above this many tasks the individual
 * view is unavailable and only the grouped view, one node per planned call, is drawn.
 */
const INDIVIDUAL_VIEW_MAX_TASKS = 300;
const GROUP_NODE_TYPE = "taskGroup";

type DagViewMode = "grouped" | "individual";

/** Status classes use the theme's semantic colors so nodes stay readable on every theme. */
export const getStatusClasses = (status: string): string => {
  switch (status) {
    case "running":
      return "border-info bg-info/10 text-info";
    case "completed":
      return "border-success bg-success/10 text-success";
    case "scheduled":
      return "border-warning bg-warning/10 text-warning";
    case "failed":
      return "border-error bg-error/10 text-error";
    case "cancelled":
      return "border-base-content/40 bg-base-content/5 text-base-content/60";
    default:
      return "border-base-300 bg-base-200 text-base-content/60";
  }
};

/** Edge stroke and arrow follow the theme's content color. */
export const EDGE_COLOR = "color-mix(in oklch, var(--color-base-content) 45%, transparent)";

interface NodeData extends Record<string, unknown> {
  name: string;
  status: string;
  startAt?: string;
  elapsedTime?: string;
  warnings?: TaskWarning[];
  /** True while this node's result is open in the preview sidebar. */
  isSelected: boolean;
}

const CustomNode = ({ data }: NodeProps) => {
  const nodeData = data as NodeData;
  return (
    <div
      className={`group relative flex h-[60px] min-w-[150px] max-w-[300px] cursor-pointer flex-col justify-center rounded-[var(--radius-field)] border-2 px-4 shadow-xs ${getStatusClasses(
        nodeData.status,
      )} ${nodeData.isSelected ? "ring-2 ring-primary ring-offset-2 ring-offset-base-200" : ""}`}
      aria-current={nodeData.isSelected ? "true" : undefined}
    >
      <Handle type="target" position={Position.Left} />
      <div className="font-medium truncate">{nodeData.name}</div>
      <div className="flex items-center gap-1">
        <span className="text-sm font-medium truncate">{nodeData.status}</span>
        <TaskWarningsBadge warnings={nodeData.warnings} />
      </div>
      {nodeData.startAt && (
        <div className="tooltip tooltip-bottom absolute -bottom-12 opacity-0 group-hover:opacity-100 transition-opacity bg-base-300 p-2 rounded text-xs whitespace-nowrap z-10">
          <div>Start: {formatDateTime(nodeData.startAt)}</div>
          {nodeData.elapsedTime && <div>Duration: {nodeData.elapsedTime}</div>}
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
};

interface GroupNodeData extends Record<string, unknown> {
  label: string;
  stepId: string | null;
  status: string;
  total: number;
  completed: number;
  failed: number;
  withWarnings: number;
  /** True while this group's task list is open. */
  isSelected: boolean;
}

/**
 * One node for every run of a planned call. The node is a button so keyboard users can open the
 * task list: its click, from a pointer or from Enter and Space, bubbles to React Flow's
 * `onNodeClick`, which opens the list.
 */
const TaskGroupNode = ({ data }: NodeProps<Node<GroupNodeData>>) => (
  <div
    className={`relative h-[76px] w-[220px] rounded-[var(--radius-field)] border-2 shadow-xs ${getStatusClasses(
      data.status,
    )} ${data.isSelected ? "ring-2 ring-primary ring-offset-2 ring-offset-base-200" : ""}`}
  >
    <Handle type="target" position={Position.Left} />
    <button
      type="button"
      aria-expanded={data.isSelected}
      className="flex h-full w-full cursor-pointer flex-col justify-center gap-1 px-4 text-left"
    >
      <span className="w-full truncate font-medium" title={data.label}>
        {data.label}
      </span>
      <span className="flex items-center gap-1">
        <span className="text-sm font-medium">
          {data.completed}/{data.total} completed
        </span>
        {data.failed > 0 && (
          <span className="badge badge-error badge-xs">{data.failed} failed</span>
        )}
        {data.withWarnings > 0 && (
          <span className="badge badge-warning badge-xs gap-0.5 px-1">
            <TriangleAlert aria-hidden="true" className="h-2.5 w-2.5" strokeWidth={2.5} />
            <span className="sr-only">{data.withWarnings} with warnings</span>
            <span aria-hidden="true">{data.withWarnings}</span>
          </span>
        )}
      </span>
    </button>
    <Handle type="source" position={Position.Right} />
  </div>
);

const nodeTypes: NodeTypes = {
  custom: CustomNode,
  [GROUP_NODE_TYPE]: TaskGroupNode,
};

const EDGE_STYLE = { stroke: EDGE_COLOR, strokeWidth: 2 };

/** Positions the nodes left to right with Dagre; nodes must carry their width and height. */
function layoutWithDagre(nodes: Node[], edges: Edge[]): Node[] {
  const dagreGraph = new dagre.graphlib.Graph();
  dagreGraph.setDefaultEdgeLabel(() => ({}));
  dagreGraph.setGraph({
    rankdir: "LR",
    nodesep: 80,
    ranksep: 200,
    ranker: "network-simplex",
  });
  nodes.forEach((node) => {
    dagreGraph.setNode(node.id, { width: node.width, height: node.height });
  });
  edges.forEach((edge) => {
    dagreGraph.setEdge(edge.source, edge.target);
  });
  dagre.layout(dagreGraph);
  return nodes.map((node) => {
    const nodeWithPosition = dagreGraph.node(node.id);
    return {
      ...node,
      position: {
        x: nodeWithPosition.x - node.width! / 2,
        y: nodeWithPosition.y - node.height! / 2,
      },
    };
  });
}

function layoutIndividualTasks(tasks: readonly ExecutionDagTask[]): {
  nodes: Node[];
  edges: Edge[];
} {
  const initialNodes: Node[] = tasks.map((task) => ({
    id: task.task_id,
    type: "custom",
    position: { x: 0, y: 0 },
    data: {
      name: task.name,
      status: task.status,
      startAt: task.start_at,
      elapsedTime: task.elapsed_time,
      warnings: task.warnings,
      isSelected: false,
    } satisfies NodeData,
    width: 180,
    height: 60,
  }));

  const edges: Edge[] = tasks
    .filter(
      (task): task is ExecutionDagTask & { upstream_id: string } =>
        typeof task.upstream_id === "string" && task.upstream_id !== "",
    )
    .map((task) => ({
      id: `${task.upstream_id}-${task.task_id}`,
      source: task.upstream_id,
      target: task.task_id,
      type: "smoothstep",
      style: EDGE_STYLE,
    }));

  return { nodes: layoutWithDagre(initialNodes, edges), edges };
}

function layoutTaskGroups(
  groups: readonly ExecutionTaskGroup[],
  groupEdges: readonly { id: string; source: string; target: string }[],
): { nodes: Node[]; edges: Edge[] } {
  const initialNodes: Node[] = groups.map((group) => ({
    id: group.key,
    type: GROUP_NODE_TYPE,
    position: { x: 0, y: 0 },
    data: {
      label: group.label,
      stepId: group.stepId,
      status: group.status,
      total: group.tasks.length,
      completed: group.completed,
      failed: group.failed,
      withWarnings: group.withWarnings,
      isSelected: false,
    } satisfies GroupNodeData,
    width: 220,
    height: 76,
  }));
  const edges: Edge[] = groupEdges.map((edge) => ({
    ...edge,
    type: "smoothstep",
    style: EDGE_STYLE,
  }));
  return { nodes: layoutWithDagre(initialNodes, edges), edges };
}

/** Grouped and individual view buttons; the individual view is disabled for large executions. */
function DagViewModeToggle({
  viewMode,
  onChange,
  individualDisabled,
}: {
  viewMode: DagViewMode;
  onChange: (mode: DagViewMode) => void;
  individualDisabled: boolean;
}) {
  const reasonId = useId();
  return (
    <div className="flex items-center gap-2">
      <div role="group" aria-label="Graph view" className="join">
        <button
          type="button"
          aria-pressed={viewMode === "grouped"}
          className={`btn btn-xs join-item ${viewMode === "grouped" ? "btn-active" : ""}`}
          onClick={() => onChange("grouped")}
        >
          <Boxes data-icon="inline-start" aria-hidden="true" />
          Grouped
        </button>
        <button
          type="button"
          aria-pressed={viewMode === "individual"}
          aria-describedby={individualDisabled ? reasonId : undefined}
          disabled={individualDisabled}
          className={`btn btn-xs join-item ${viewMode === "individual" ? "btn-active" : ""}`}
          onClick={() => onChange("individual")}
        >
          <Workflow data-icon="inline-start" aria-hidden="true" />
          Individual
        </button>
      </div>
      {individualDisabled && (
        <span id={reasonId} className="text-xs text-base-content/60">
          Individual view shows up to {INDIVIDUAL_VIEW_MAX_TASKS} tasks
        </span>
      )}
    </div>
  );
}

interface ExecutionDAGProps {
  tasks: ExecutionDagTask[];
}

/**
 * React Flow canvas for the execution graph. Starts unlocked with pan and zoom enabled;
 * the Controls lock button locks or unlocks pan and zoom. Locking resets the view to the default
 * fitted view and hides the Controls zoom and fit buttons so it stays there. Nodes stay at their
 * computed layout: they cannot be dragged, so dragging on a node pans the canvas.
 */
function FlowContent({
  nodes,
  edges,
  onNodeClick,
  isFullscreen,
  isPreviewOpen,
  viewToggle,
  hint,
}: {
  nodes: Node[];
  edges: Edge[];
  onNodeClick: (node: Node) => void;
  isFullscreen: boolean;
  isPreviewOpen: boolean;
  viewToggle: ReactNode;
  hint: string;
}) {
  const { fitView } = useReactFlow();
  const [isLocked, setIsLocked] = useState(false);

  // Unlocked, the viewport is the user's pan/zoom: only the locked canvas refits when its
  // container size changes, so the user's view survives fullscreen and preview toggles.
  const isLockedRef = useRef(isLocked);
  useEffect(() => {
    isLockedRef.current = isLocked;
  }, [isLocked]);

  // Fit once on mount, then re-fit the locked canvas whenever fullscreen changes its size.
  // The ref is set when the fit runs so a cancelled frame (Strict Mode re-run) is retried.
  const fittedFullscreen = useRef<boolean | null>(null);
  useEffect(() => {
    if (fittedFullscreen.current === isFullscreen) return;
    if (fittedFullscreen.current !== null && !isLockedRef.current) {
      fittedFullscreen.current = isFullscreen;
      return;
    }
    const frame = requestAnimationFrame(() => {
      fittedFullscreen.current = isFullscreen;
      fitView({ ...FIT_VIEW_OPTIONS, duration: 0 });
    });
    return () => cancelAnimationFrame(frame);
  }, [isFullscreen, fitView]);

  // The canvas gives up width to the preview sidebar with a CSS transition; once that has
  // finished, glide the locked graph into the space that is left. The time the transition settles
  // is kept so that locking mid-transition still fits the final width: the lock button fits the
  // intermediate width at once, and this effect fits again when the transition ends. Unlocking
  // re-runs the effect, so its cleanup cancels a pending fit that would otherwise reset the
  // user's new viewport.
  const previousPreviewOpen = useRef(isPreviewOpen);
  const previewSettlesAt = useRef(0);
  useEffect(() => {
    if (previousPreviewOpen.current !== isPreviewOpen) {
      previousPreviewOpen.current = isPreviewOpen;
      previewSettlesAt.current = Date.now() + PREVIEW_TRANSITION_MS + 50;
    }
    if (!isLocked) return;
    const delay = previewSettlesAt.current - Date.now();
    if (delay <= 0) return;
    const timer = setTimeout(() => {
      fitView({ ...FIT_VIEW_OPTIONS, duration: PREVIEW_TRANSITION_MS });
    }, delay);
    return () => clearTimeout(timer);
  }, [isPreviewOpen, isLocked, fitView]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      fitView
      className="bg-base-200"
      minZoom={0.1}
      maxZoom={1.5}
      zoomOnScroll={!isLocked}
      panOnScroll={false}
      panOnDrag={!isLocked}
      zoomOnPinch={!isLocked}
      zoomOnDoubleClick={!isLocked}
      preventScrolling={!isLocked}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      defaultEdgeOptions={{
        type: "smoothstep",
        style: { strokeWidth: 2 },
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: EDGE_COLOR,
        },
      }}
      fitViewOptions={FIT_VIEW_OPTIONS}
      onNodeClick={(_, node) => onNodeClick(node)}
    >
      <Background />
      <Controls
        showInteractive={false}
        showZoom={!isLocked}
        showFitView={!isLocked}
        fitViewOptions={FIT_VIEW_OPTIONS}
      >
        <ControlButton
          onClick={() => {
            if (!isLocked) {
              fitView({ ...FIT_VIEW_OPTIONS, duration: 0 });
            }
            setIsLocked(!isLocked);
          }}
          title={isLocked ? "Unlock view" : "Lock view"}
          aria-label={isLocked ? "Unlock view" : "Lock view"}
        >
          {isLocked ? (
            <Lock size={12} style={{ fill: "none" }} />
          ) : (
            <LockOpen size={12} style={{ fill: "none" }} />
          )}
        </ControlButton>
      </Controls>
      <Panel
        position="top-left"
        className="bg-base-100 p-2 rounded flex flex-wrap items-center gap-2"
      >
        {viewToggle}
        <div className="text-sm">{hint}</div>
        {!isLocked && (
          <button
            type="button"
            onClick={() => fitView({ ...FIT_VIEW_OPTIONS, duration: 300 })}
            className="btn btn-sm btn-ghost"
            title="Fit to view"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              className="h-4 w-4"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M4 8V4m0 0h4M4 4l5 5m11-1V4m-4 0h4m0 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4"
              />
            </svg>
          </button>
        )}
      </Panel>
    </ReactFlow>
  );
}

/**
 * Execution task graph with fullscreen support. Selecting a node opens the selected task's result
 * in the same preview sidebar the Task Results page uses.
 */
export function ExecutionDAG({ tasks }: ExecutionDAGProps) {
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [viewModeChoice, setViewModeChoice] = useState<DagViewMode | null>(null);
  const [openGroupKey, setOpenGroupKey] = useState<string | null>(null);

  const grouping = useMemo(() => groupExecutionTasks(tasks), [tasks]);
  const isLarge = tasks.length > AUTO_GROUP_THRESHOLD;
  const individualDisabled = tasks.length > INDIVIDUAL_VIEW_MAX_TASKS;
  const showViewToggle = isLarge || grouping.hasRepeatedGroups;
  const defaultViewMode: DagViewMode = isLarge ? "grouped" : "individual";
  const viewMode: DagViewMode = individualDisabled
    ? "grouped"
    : showViewToggle
      ? (viewModeChoice ?? defaultViewMode)
      : defaultViewMode;
  const isGrouped = viewMode === "grouped";

  // Only the view on screen is laid out, once per task list.
  const individualLayout = useMemo(
    () => (isGrouped ? null : layoutIndividualTasks(tasks)),
    [isGrouped, tasks],
  );
  const groupedLayout = useMemo(
    () => (isGrouped ? layoutTaskGroups(grouping.groups, grouping.edges) : null),
    [isGrouped, grouping],
  );
  const layout = groupedLayout ?? individualLayout ?? { nodes: [], edges: [] };

  const openGroup = isGrouped
    ? (grouping.groups.find((group) => group.key === openGroupKey) ?? null)
    : null;
  const closeGroup = useCallback(() => setOpenGroupKey(null), []);
  const escapeGroup = useCallback(() => {
    // The preview closes first, even when the list was reopened on top of it.
    if (selectedTaskId !== null) return false;
    closeGroup();
  }, [selectedTaskId, closeGroup]);
  useEscapeLayer(openGroup !== null, escapeGroup);
  // Escape closes the preview, then the task list, then fullscreen, whichever opened first.
  const { isFullscreen, toggleFullscreen } = useFullscreenPanel({
    deferEscape: openGroup !== null || selectedTaskId !== null,
  });

  const highlightedId = isGrouped ? openGroup?.key : selectedTaskId;
  const nodes = useMemo(
    () =>
      layout.nodes.map((node) => ({
        ...node,
        data: { ...node.data, isSelected: node.id === highlightedId },
      })),
    [layout.nodes, highlightedId],
  );
  const { edges } = layout;

  const handleNodeClick = (node: Node) => {
    if (node.type === GROUP_NODE_TYPE) {
      setOpenGroupKey(node.id);
    } else {
      setSelectedTaskId(node.id);
    }
  };

  return (
    <div className={isFullscreen ? gridFullscreenPanelClass : ""}>
      {isFullscreen && (
        <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
          <h2 className="text-sm font-medium">Execution Flow</h2>
        </div>
      )}

      <div className={isFullscreen ? "flex-1 min-h-0" : "h-[600px]"}>
        <ReactFlowProvider>
          <div
            data-testid="execution-flow-canvas"
            className={`relative h-full transition-[margin] duration-300 ${
              // The sidebar is 40vw wide; subtract what already separates the canvas from the
              // viewport edge (card and page padding, or the fullscreen panel padding).
              selectedTaskId
                ? isFullscreen
                  ? "lg:mr-[calc(40vw-1rem)]"
                  : "lg:mr-[calc(40vw-2.5rem)]"
                : ""
            }`}
          >
            <FlowContent
              nodes={nodes}
              edges={edges}
              onNodeClick={handleNodeClick}
              isFullscreen={isFullscreen}
              isPreviewOpen={selectedTaskId !== null}
              viewToggle={
                showViewToggle ? (
                  <DagViewModeToggle
                    viewMode={viewMode}
                    onChange={setViewModeChoice}
                    individualDisabled={individualDisabled}
                  />
                ) : null
              }
              hint={
                isGrouped
                  ? "Select a group to list its tasks"
                  : "Select a node to preview its result"
              }
            />
            {openGroup && (
              <ExecutionDAGGroupPanel
                key={openGroup.key}
                group={openGroup}
                selectedTaskId={selectedTaskId}
                onSelectTask={setSelectedTaskId}
                onClose={closeGroup}
              />
            )}
            <GridFullscreenButton isFullscreen={isFullscreen} onToggle={toggleFullscreen} />
          </div>
        </ReactFlowProvider>
      </div>

      <TaskResultPreviewSidebar
        taskId={selectedTaskId}
        onClose={() => setSelectedTaskId(null)}
        showExecutionLink={false}
      />
    </div>
  );
}
