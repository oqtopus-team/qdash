import { useEffect, useRef, type ReactNode } from "react";

import {
  Background,
  ControlButton,
  Controls,
  MarkerType,
  Panel,
  ReactFlow,
  useReactFlow,
  type Edge,
  type FitViewOptions,
  type Node,
} from "@xyflow/react";
import { Lock, LockOpen } from "lucide-react";

import "@xyflow/react/dist/style.css";

import {
  DagFocusRunningButton,
  type DagNavigatorState,
  DagTaskNavigator,
} from "./ExecutionDagControls";
import { EDGE_COLOR, nodeTypes } from "./ExecutionDagNodes";

const FIT_VIEW_OPTIONS: FitViewOptions = {
  padding: { top: "56px", bottom: "60px", left: "32px", right: "32px" },
  minZoom: 0.1,
  maxZoom: 1.5,
};
/** Matches the sidebar's slide and the canvas margin transition (Tailwind `duration-300`). */
const PREVIEW_TRANSITION_MS = 300;

/** Focused nodes zoom in enough to reveal inline thumbnails on 64Q–144Q matrix cards. */
const FOCUS_VIEW_OPTIONS = { padding: 0.14, minZoom: 0.1, maxZoom: 2.2, duration: 300 };

/** Nodes to bring into view, or null for the whole graph. */
export interface DagFitRequest {
  nodeIds: readonly string[] | null;
}

/**
 * React Flow canvas for the execution graph. Starts unlocked with pan and zoom enabled;
 * the Controls lock button locks or unlocks pan and zoom. Locking resets the view to the default
 * fitted view and hides the Controls zoom and fit buttons so it stays there. Nodes stay at their
 * computed layout: they cannot be dragged, so dragging on a node pans the canvas.
 */
export function ExecutionFlowCanvas({
  nodes,
  edges,
  onNodeClick,
  isFullscreen,
  isPreviewOpen,
  isLocked,
  onLockedChange,
  runningNodeIds,
  viewToggle,
  hint,
  legend,
  navigator = null,
  fitRequest = null,
  openingNodeIds = null,
}: {
  nodes: Node[];
  edges: Edge[];
  onNodeClick: (node: Node) => void;
  isFullscreen: boolean;
  isPreviewOpen: boolean;
  isLocked: boolean;
  onLockedChange: (isLocked: boolean) => void;
  /** Nodes with a task running now, for the button that centers them. */
  runningNodeIds: readonly string[];
  viewToggle: ReactNode;
  hint: ReactNode;
  /** What the edges mean, shown over the canvas. */
  legend?: ReactNode;
  /** The bar that steps through the calls, drawn under the graph when there is no legend. */
  navigator?: DagNavigatorState | null;
  /** A new object brings its nodes into view, once the nodes the user asked for are drawn. */
  fitRequest?: DagFitRequest | null;
  /** The nodes an unlocked canvas opens on; null for the whole graph. */
  openingNodeIds?: readonly string[] | null;
}) {
  const { fitView } = useReactFlow();

  // Unlocked, the viewport is the user's pan/zoom: only the locked canvas refits when its
  // container size changes, so the user's view survives fullscreen and preview toggles.
  const isLockedRef = useRef(isLocked);
  useEffect(() => {
    isLockedRef.current = isLocked;
  }, [isLocked]);

  const openingNodes = useRef(openingNodeIds);

  // Fit once on mount, then re-fit the locked canvas whenever fullscreen changes its size.
  // The ref is set when the fit runs so a cancelled frame (Strict Mode re-run) is retried.
  const fittedFullscreen = useRef<boolean | null>(null);
  useEffect(() => {
    if (fittedFullscreen.current === isFullscreen) return;
    if (fittedFullscreen.current !== null && !isLockedRef.current) {
      fittedFullscreen.current = isFullscreen;
      return;
    }
    const isOpening = fittedFullscreen.current === null;
    const frame = requestAnimationFrame(() => {
      fittedFullscreen.current = isFullscreen;
      const opening = isOpening && !isLockedRef.current ? openingNodes.current : null;
      void fitView({
        ...FIT_VIEW_OPTIONS,
        ...(opening && { nodes: opening.map((id) => ({ id })) }),
        duration: 0,
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [isFullscreen, fitView]);

  // Collapsing or expanding a step moves the nodes under the user's viewport, so the view follows
  // what they asked for. A poll that adds nodes makes no request and leaves the viewport alone.
  const handledFitRequest = useRef(fitRequest);
  useEffect(() => {
    if (!fitRequest || handledFitRequest.current === fitRequest) return;
    const frame = requestAnimationFrame(() => {
      handledFitRequest.current = fitRequest;
      if (isLockedRef.current || fitRequest.nodeIds === null) {
        void fitView({ ...FIT_VIEW_OPTIONS, duration: 300 });
      } else {
        void fitView({ ...FOCUS_VIEW_OPTIONS, nodes: fitRequest.nodeIds.map((id) => ({ id })) });
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [fitRequest, fitView]);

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

  const focusRunning = () =>
    void fitView({ ...FOCUS_VIEW_OPTIONS, nodes: runningNodeIds.map((id) => ({ id })) });
  // The navigator carries the running jump; without it the toolbar does.
  const showNavigator = navigator !== null && !legend;

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      fitView
      className="bg-base-200"
      minZoom={0.1}
      // Deep enough to zoom into inline thumbnails even on an unfiltered 1024 qubit matrix card.
      maxZoom={10}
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
        className="overflow-hidden rounded-field border border-base-300/70 bg-base-100/95 shadow-xs [&>button]:border-base-300/70 [&>button]:bg-transparent [&>button]:text-base-content [&>button]:hover:bg-base-200 [&>button>svg]:fill-current"
      >
        <ControlButton
          onClick={() => {
            if (!isLocked) {
              fitView({ ...FIT_VIEW_OPTIONS, duration: 0 });
            }
            onLockedChange(!isLocked);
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
        className="flex flex-wrap items-center gap-2 rounded-field border border-base-300/60 bg-base-100/95 px-2 py-1 shadow-xs backdrop-blur-xs"
      >
        {viewToggle}
        {hint && <div className="px-1 text-xs text-base-content/70">{hint}</div>}
        {runningNodeIds.length > 0 && !showNavigator && (
          // A locked canvas stays on the fitted view, which already shows every node.
          <DagFocusRunningButton onFocus={focusRunning} disabled={isLocked} />
        )}
      </Panel>
      {legend && (
        <Panel position="bottom-center" className="rounded bg-base-100 px-3 py-2">
          {legend}
        </Panel>
      )}
      {showNavigator && (
        <Panel position="bottom-center">
          <DagTaskNavigator
            {...navigator}
            hasRunning={runningNodeIds.length > 0}
            onFocusRunning={focusRunning}
            isLocked={isLocked}
          />
        </Panel>
      )}
    </ReactFlow>
  );
}
