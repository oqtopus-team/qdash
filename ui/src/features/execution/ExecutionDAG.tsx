import { useCallback, useMemo, useState, type ReactNode } from "react";

import { ReactFlowProvider, type Node } from "@xyflow/react";

import type { ExecutionGraphResponse, GetExecutionParams, Task } from "@/schemas";

import { TaskResultPreviewSidebar } from "@/features/task-results/TaskResultPreviewSidebar";
import {
  GridFullscreenButton,
  gridFullscreenPanelClass,
} from "@/components/ui/GridFullscreenButton";
import { useBrowseExecution } from "@/hooks/useBrowseQueries";
import { useEscapeLayer, useFullscreenPanel } from "@/hooks/useFullscreenPanel";

import { ExecutionDAGGroupPanel, type GroupPanelView } from "./ExecutionDAGGroupPanel";
import {
  type DagSource,
  DagSourceToggle,
  DagStepControls,
  type DagViewMode,
  DagViewModeToggle,
  PlannedWorkflowLegend,
  TaskDependencyLegend,
} from "./ExecutionDagControls";
import {
  GROUP_NODE_SIZE,
  GROUP_NODE_TYPE,
  type GroupNodeData,
  type NodeData,
  STEP_NODE_TYPE,
  type StepNodeData,
  TASK_NODE_SIZE,
} from "./ExecutionDagNodes";
import { type DagFitRequest, ExecutionFlowCanvas } from "./ExecutionFlowCanvas";
import { dagTopologyKey } from "./executionDagLayout";
import { type DagStep, collapsedEdges, dagSteps, summarizeDagStep } from "./executionDagSteps";
import { distinctCallId } from "./executionTopologyTasks";
import { type PlannedWorkflow, usePlannedWorkflow } from "./usePlannedWorkflow";
import { useStableDagLayout } from "./useStableDagLayout";

/**
 * Dagre lays out the individual view in superlinear time, React Flow then renders every node, and
 * the full result of every task has to be read first. Above this many tasks the individual view is
 * unavailable and only the grouped view, one node per planned call, is drawn.
 */
const INDIVIDUAL_VIEW_MAX_TASKS = 300;

/** The individual view draws this execution's own tasks and nothing of its run's other steps. */
const INDIVIDUAL_TASKS_PARAMS = {
  include_tasks: true,
  include_run_progress: false,
} as const satisfies GetExecutionParams;

const NO_TASKS: readonly ExecutionDagTask[] = [];
const NO_STEPS: ReadonlySet<string> = new Set();

/** A task result drawn as its own node in the individual view. */
type ExecutionDagTask = Task & { task_id: string };

/** The task's name with its target, and its call when that is not the task name. */
function individualTaskName(task: ExecutionDagTask): string {
  const callId = distinctCallId(task);
  const name = `${task.name || "Unnamed Task"}${callId ? ` (${callId})` : ""}`;
  return task.qid ? `${task.qid}-${name}` : name;
}

interface ExecutionDAGProps {
  graph: ExecutionGraphResponse;
  /** How often to reload task lists while the execution runs; false once it has ended. */
  pollInterval: number | false;
  /** The workflow of the run the execution belongs to, when it recorded one. */
  planned?: PlannedWorkflow | null;
}

/**
 * Execution task graph with fullscreen support, drawn from the aggregated graph: one node per
 * planned call, whose tasks are listed when it is selected. The individual view reads the full
 * execution, so it is requested only once the user opens it. Selecting a task opens its result in
 * the same preview sidebar the Task Results page uses. The calls of a step can be collapsed into
 * one node.
 *
 * This is what was recorded: a line leads from a task's recorded upstream task to it. With a
 * planned workflow the user can switch to every step of the run instead, where a line only says
 * what comes first. The two are never drawn together, as their lines mean different things.
 */
export function ExecutionDAG({ graph, pollInterval, planned = null }: ExecutionDAGProps) {
  const executionId = graph.execution_id;
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [viewModeChoice, setViewModeChoice] = useState<DagViewMode>("grouped");
  const [openNodeId, setOpenNodeId] = useState<string | null>(null);
  const [panelView, setPanelView] = useState<GroupPanelView>({ status: null, page: 0 });
  const [isLocked, setIsLocked] = useState(false);
  const [sourceChoice, setSourceChoice] = useState<DagSource>("actual");
  const [collapsedChoice, setCollapsedChoice] = useState(NO_STEPS);
  const [fitRequest, setFitRequest] = useState<DagFitRequest | null>(null);

  const isPlanned = planned !== null && sourceChoice === "planned";
  // The plan is laid out only while it is drawn.
  const plannedView = usePlannedWorkflow(isPlanned ? planned : null, executionId);
  const wantsIndividual =
    viewModeChoice === "individual" &&
    graph.aggregated &&
    graph.total_tasks <= INDIVIDUAL_VIEW_MAX_TASKS;
  const individual = useBrowseExecution(executionId, INDIVIDUAL_TASKS_PARAMS, {
    enabled: wantsIndividual && !isPlanned,
    refetchInterval: (query) =>
      (query.state.data?.data.task.length ?? 0) > INDIVIDUAL_VIEW_MAX_TASKS ? false : pollInterval,
  });
  const returnedTasks = wantsIndividual ? individual.data?.data.task : undefined;
  // The tasks are read after the graph, so a running execution may have passed the limit since.
  const individualDisabled =
    Math.max(graph.total_tasks, returnedTasks?.length ?? 0) > INDIVIDUAL_VIEW_MAX_TASKS;
  const viewMode: DagViewMode = wantsIndividual && !individualDisabled ? "individual" : "grouped";
  const individualTasks = viewMode === "individual" ? returnedTasks : undefined;
  // The grouped graph stays on screen until the tasks have arrived.
  const isGrouped = individualTasks === undefined;
  const drawnTasks = useMemo(
    () =>
      individualTasks?.filter((task): task is ExecutionDagTask => Boolean(task.task_id)) ??
      NO_TASKS,
    [individualTasks],
  );

  const steps = useMemo(() => dagSteps(graph.nodes), [graph.nodes]);
  // One step is the whole graph; collapsing it would only hide its calls.
  const collapsedIds = steps.length > 1 ? collapsedChoice : NO_STEPS;
  const collapsedSteps = useMemo(
    () => steps.filter(({ stepId }) => collapsedIds.has(stepId)),
    [steps, collapsedIds],
  );
  const callNodes = useMemo(
    () => graph.nodes.filter(({ step_id }) => !step_id || !collapsedIds.has(step_id)),
    [graph.nodes, collapsedIds],
  );
  const groupedLayout = useStableDagLayout(
    useMemo(
      () =>
        dagTopologyKey(
          [
            ...callNodes.map(({ node_id }) => node_id),
            ...collapsedSteps.map(({ nodeId }) => nodeId),
          ],
          collapsedEdges(graph.edges, collapsedSteps),
        ),
      [graph.edges, callNodes, collapsedSteps],
    ),
    GROUP_NODE_SIZE,
  );
  const individualLayout = useStableDagLayout(
    useMemo(
      () =>
        dagTopologyKey(
          drawnTasks.map((task) => task.task_id),
          drawnTasks.flatMap(({ upstream_id, task_id }) =>
            upstream_id ? [{ source: upstream_id, target: task_id }] : [],
          ),
        ),
      [drawnTasks],
    ),
    TASK_NODE_SIZE,
  );

  const openNode =
    isGrouped && !isPlanned
      ? (callNodes.find((node) => node.node_id === openNodeId) ?? null)
      : null;
  const openGroup = useCallback((nodeId: string, status: string | null) => {
    setOpenNodeId(nodeId);
    setPanelView({ status, page: 0 });
  }, []);
  const showFailed = useCallback((nodeId: string) => openGroup(nodeId, "failed"), [openGroup]);
  const closeGroup = useCallback(() => setOpenNodeId(null), []);
  const escapeGroup = useCallback(() => {
    // The preview closes first, even when the list was reopened on top of it.
    if (selectedTaskId !== null) return false;
    closeGroup();
  }, [selectedTaskId, closeGroup]);
  useEscapeLayer(openNode !== null, escapeGroup);
  // Escape closes the preview, then the task list, then fullscreen, whichever opened first.
  const { isFullscreen, toggleFullscreen } = useFullscreenPanel({
    deferEscape: openNode !== null || selectedTaskId !== null,
  });

  const toggleStep = ({ stepId, nodeId, nodes: calls }: DagStep) => {
    const next = new Set(collapsedIds);
    const isExpanding = next.delete(stepId);
    if (!isExpanding) next.add(stepId);
    setCollapsedChoice(next);
    setFitRequest({ nodeIds: isExpanding ? calls.map(({ node_id }) => node_id) : [nodeId] });
  };
  const toggleAllSteps = (collapse: boolean) => {
    setCollapsedChoice(collapse ? new Set(steps.map(({ stepId }) => stepId)) : NO_STEPS);
    setFitRequest({ nodeIds: null });
  };
  const changeSource = (source: DagSource) => {
    setSourceChoice(source);
    setSelectedTaskId(null);
    closeGroup();
  };

  const highlightedId = isGrouped ? openNode?.node_id : selectedTaskId;
  const nodes = useMemo(
    (): Node[] =>
      isGrouped
        ? [
            ...callNodes.map((node) => ({
              id: node.node_id,
              type: GROUP_NODE_TYPE,
              position: groupedLayout.positionOf(node.node_id),
              data: {
                node,
                isSelected: node.node_id === highlightedId,
                onShowFailed: showFailed,
              } satisfies GroupNodeData,
              ...GROUP_NODE_SIZE,
            })),
            ...collapsedSteps.map((step) => ({
              id: step.nodeId,
              type: STEP_NODE_TYPE,
              position: groupedLayout.positionOf(step.nodeId),
              data: { step: summarizeDagStep(step) } satisfies StepNodeData,
              ...GROUP_NODE_SIZE,
            })),
          ]
        : drawnTasks.map((task) => ({
            id: task.task_id,
            type: "custom",
            position: individualLayout.positionOf(task.task_id),
            data: {
              name: individualTaskName(task),
              status: task.status ?? "unknown",
              startAt: task.start_at ?? undefined,
              elapsedTime: task.elapsed_time ?? undefined,
              warnings: task.warnings,
              isSelected: task.task_id === highlightedId,
            } satisfies NodeData,
            ...TASK_NODE_SIZE,
          })),
    [
      isGrouped,
      callNodes,
      collapsedSteps,
      drawnTasks,
      groupedLayout,
      individualLayout,
      highlightedId,
      showFailed,
    ],
  );
  const { edges } = isGrouped ? groupedLayout : individualLayout;
  const runningNodeIds = isGrouped
    ? [
        ...callNodes.filter((node) => node.running > 0).map((node) => node.node_id),
        ...collapsedSteps
          .filter((step) => step.nodes.some((node) => node.running > 0))
          .map(({ nodeId }) => nodeId),
      ]
    : drawnTasks.filter((task) => task.status === "running").map((task) => task.task_id);

  let hint: ReactNode = isGrouped
    ? "Select a group to list its tasks"
    : "Select a node to preview its result";
  if (isPlanned) {
    hint = "Every step of the run, started or not";
  } else if (viewMode === "individual" && isGrouped) {
    hint = individual.isError ? (
      <span role="alert">Could not load the individual tasks</span>
    ) : (
      <span role="status">Loading individual tasks…</span>
    );
  }

  const handleNodeClick = (node: Node) => {
    if (isPlanned) return;
    if (node.type === GROUP_NODE_TYPE) {
      openGroup(node.id, null);
    } else if (node.type === STEP_NODE_TYPE) {
      const step = steps.find(({ nodeId }) => nodeId === node.id);
      if (step) toggleStep(step);
    } else {
      setSelectedTaskId(node.id);
    }
  };

  const sourceToggle = planned ? (
    <DagSourceToggle source={isPlanned ? "planned" : "actual"} onChange={changeSource} />
  ) : null;

  const fullscreenHeader = isFullscreen && (
    <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
      <h2 className="text-sm font-medium">Execution Flow</h2>
    </div>
  );

  if (graph.nodes.length === 0 && !isPlanned) {
    // Fullscreen entered from the plan stays on, so the way out of it has to stay as well.
    return (
      <div className={isFullscreen ? gridFullscreenPanelClass : "flex flex-col items-start gap-3"}>
        {fullscreenHeader}
        {sourceToggle}
        <p className="w-full rounded-box border border-dashed border-base-300 py-12 text-center text-sm text-base-content/60">
          {pollInterval === false ? "No tasks were recorded" : "Waiting for the first task"}
        </p>
        {isFullscreen && <GridFullscreenButton isFullscreen onToggle={toggleFullscreen} />}
      </div>
    );
  }

  return (
    <div className={isFullscreen ? gridFullscreenPanelClass : ""}>
      {fullscreenHeader}

      {steps.length > 1 && isGrouped && !isPlanned && (
        <DagStepControls
          steps={steps}
          collapsedIds={collapsedIds}
          onToggle={toggleStep}
          onToggleAll={toggleAllSteps}
        />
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
            <ExecutionFlowCanvas
              // Each view has its own layout, so it opens fitted instead of at another's viewport.
              key={isPlanned ? "planned" : isGrouped ? "grouped" : "individual"}
              nodes={isPlanned ? plannedView.nodes : nodes}
              edges={isPlanned ? plannedView.edges : edges}
              onNodeClick={handleNodeClick}
              isFullscreen={isFullscreen}
              isPreviewOpen={selectedTaskId !== null}
              isLocked={isLocked}
              onLockedChange={setIsLocked}
              runningNodeIds={isPlanned ? plannedView.runningNodeIds : runningNodeIds}
              viewToggle={
                <>
                  {sourceToggle}
                  {graph.aggregated && !isPlanned && (
                    <DagViewModeToggle
                      viewMode={viewMode}
                      onChange={setViewModeChoice}
                      individualDisabled={individualDisabled}
                      maxTasks={INDIVIDUAL_VIEW_MAX_TASKS}
                    />
                  )}
                </>
              }
              hint={hint}
              legend={isPlanned ? <PlannedWorkflowLegend /> : <TaskDependencyLegend />}
              fitRequest={fitRequest}
              openingNodeIds={isPlanned ? plannedView.openingNodeIds : null}
            />
            {openNode && (
              <ExecutionDAGGroupPanel
                key={openNode.node_id}
                executionId={executionId}
                node={openNode}
                view={panelView}
                onViewChange={setPanelView}
                pollInterval={pollInterval}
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
