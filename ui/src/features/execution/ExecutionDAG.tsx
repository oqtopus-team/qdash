import { useCallback, useMemo, useState, type ReactNode } from "react";

import { ReactFlowProvider, type Node } from "@xyflow/react";

import type {
  ExecutionGraphEdge,
  ExecutionGraphNode,
  ExecutionGraphResponse,
  GetExecutionGraphParams,
  GetExecutionParams,
  Task,
  TaskResultListItem,
} from "@/schemas";

import { TaskResultPreviewSidebar } from "@/features/task-results/TaskResultPreviewSidebar";
import {
  useFigureCacheScope,
  useOptionalResultScope,
} from "@/features/task-results/browse/useFigurePreviewUrl";
import {
  GridFullscreenButton,
  gridFullscreenPanelClass,
} from "@/components/ui/GridFullscreenButton";
import {
  useBrowseExecution,
  useBrowseExecutionGraph,
  useBrowseTaskResultList,
} from "@/hooks/useBrowseQueries";
import { useEscapeLayer, useFullscreenPanel } from "@/hooks/useFullscreenPanel";

import { ExecutionDAGGroupPanel } from "./ExecutionDAGGroupPanel";
import type { NodeTaskView } from "./useNodeTaskPage";
import {
  DagMatrixFilter,
  type DagNavigatorState,
  DagQubitFocusChip,
  type DagSource,
  DagSourceToggle,
  DagStepControls,
  type DagViewMode,
  DagViewModeToggle,
  PlannedWorkflowLegend,
} from "./ExecutionDagControls";
import {
  DAG_END_ID,
  DAG_START_ID,
  type DagNodeSize,
  type DagTerminalSize,
  dagTopologyKey,
} from "./executionDagLayout";
import {
  type DagTerminalStatus,
  GROUP_NODE_SIZE,
  GROUP_NODE_TYPE,
  type GroupNodeData,
  MATRIX_NODE_SIZE,
  MatrixCardContext,
  type MatrixCardContextValue,
  type NodeData,
  STEP_NODE_TYPE,
  type StepNodeData,
  TASK_NODE_SIZE,
  TERMINAL_NODE_SIZE,
  TERMINAL_NODE_TYPE,
  type TerminalNodeData,
} from "./ExecutionDagNodes";
import { type DagFitRequest, ExecutionFlowCanvas } from "./ExecutionFlowCanvas";
import type { MatrixCellHit } from "./ExecutionMatrixCanvas";
import { ExecutionMatrixModal } from "./ExecutionMatrixModal";
import { MatrixCellHoverPreview } from "./MatrixCellHoverPreview";
import { type DagStep, collapsedEdges, dagSteps, summarizeDagStep } from "./executionDagSteps";
import type { MuxQubitGroup } from "./executionQubitFilter";
import {
  type MatrixCell,
  type QubitMatrix,
  buildQubitMatrix,
  matrixVisibility,
} from "./executionQubitMatrix";
import { distinctCallId } from "./executionTopologyTasks";
import { FlowViewportBridge } from "./flowViewport";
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

/** The matrix cards read one light entry per task, without the targets of every node. */
const MATRIX_TASKS_PARAMS = {
  include_qids: false,
  include_tasks: true,
} as const satisfies GetExecutionGraphParams;

const TERMINALS: DagTerminalSize = { ...TERMINAL_NODE_SIZE, gap: 40 };
/** The recorded graph wraps a long chain of calls and is framed by its Start and End dots. */
const GROUPED_LAYOUT: DagNodeSize = { ...GROUP_NODE_SIZE, wrapChains: true, terminals: TERMINALS };
const MATRIX_LAYOUT: DagNodeSize = {
  ...MATRIX_NODE_SIZE,
  rankGap: 72,
  wrapChains: true,
  terminals: TERMINALS,
};
const TASK_LAYOUT: DagNodeSize = { ...TASK_NODE_SIZE, wrapChains: true };

const NO_TASKS: readonly ExecutionDagTask[] = [];
const NO_QUBIT_TASKS: readonly TaskResultListItem[] = [];
const NO_CALLS: readonly ExecutionGraphNode[] = [];
const NO_STEPS: ReadonlySet<string> = new Set();

/** The graph node ID that aggregates a task result. */
function graphNodeIdOf(task: Pick<TaskResultListItem, "invocation" | "task_name">): string {
  return JSON.stringify(
    task.invocation
      ? ["call", task.invocation.step_id ?? null, task.invocation.call_id]
      : ["task", null, task.task_name],
  );
}

/** Derive edges between one qubit's task results from the aggregated execution graph edges. */
function qubitTaskEdges(
  items: readonly TaskResultListItem[],
  graphEdges: readonly ExecutionGraphEdge[],
): { source: string; target: string }[] {
  const byNode = new Map<string, TaskResultListItem[]>();
  for (const item of items) {
    const key = graphNodeIdOf(item);
    const list = byNode.get(key) ?? [];
    list.push(item);
    byNode.set(key, list);
  }
  const edges: { source: string; target: string }[] = [];
  for (const { source, target } of graphEdges) {
    const sources = byNode.get(source);
    const targets = byNode.get(target);
    if (!sources || !targets) continue;
    for (const s of sources) {
      for (const t of targets) {
        if (s.task_id !== t.task_id) edges.push({ source: s.task_id, target: t.task_id });
      }
    }
  }
  return edges;
}

/** A task result drawn as its own node in the individual view. */
type ExecutionDagTask = Task & { task_id: string };

/** The task's name with its target, and its call when that is not the task name. */
function individualTaskName(task: ExecutionDagTask): string {
  const callId = distinctCallId(task);
  const name = `${task.name || "Unnamed Task"}${callId ? ` (${callId})` : ""}`;
  return task.qid ? `${task.qid}-${name}` : name;
}

/** A node smaller than the slot the layout gave it sits in the slot's middle, level with the rest. */
function centeredIn(
  position: { x: number; y: number },
  slot: { width: number; height: number },
  size: { width: number; height: number },
): { x: number; y: number } {
  return {
    x: position.x + (slot.width - size.width) / 2,
    y: position.y + (slot.height - size.height) / 2,
  };
}

interface DagProgress {
  failed: number;
  running: number;
  completed: number;
  total: number;
}

/** What the End dot shows: the worst of what is still open, or that every task completed. */
function terminalStatus({ failed, running, completed, total }: DagProgress): DagTerminalStatus {
  if (running > 0) return "running";
  if (failed > 0) return "failed";
  return total > 0 && completed === total ? "completed" : "pending";
}

/** A failed task in the matrix, with the call it belongs to, in the order the jump visits them. */
interface FailedMatrixCell {
  nodeId: string;
  cell: MatrixCell;
}

/** Every failed task attempt, call by call in the graph's order and qubit by qubit within a call. */
function failedMatrixCells(
  callNodes: readonly ExecutionGraphNode[],
  matrix: QubitMatrix | null,
): FailedMatrixCell[] {
  if (!matrix) return [];
  return callNodes.flatMap(({ node_id }) =>
    (matrix.failedByNode.get(node_id) ?? []).map((cell) => ({ nodeId: node_id, cell })),
  );
}

/**
 * A value the parent may own. Given a value, changes are reported and the parent's value is
 * shown; without one the component keeps its own, so it works on its own as well.
 */
function useOptionalControl<T>(
  value: T | undefined,
  onChange: ((next: T) => void) | undefined,
  fallback: T,
): [T, (next: T) => void] {
  const [own, setOwn] = useState(fallback);
  const set = useCallback(
    (next: T) => {
      setOwn(next);
      onChange?.(next);
    },
    [onChange],
  );
  return [value === undefined ? own : value, set];
}

interface ExecutionDAGProps {
  graph: ExecutionGraphResponse;
  /** How often to reload task lists while the execution runs; false once it has ended. */
  pollInterval: number | false;
  /** The workflow of the run the execution belongs to, when it recorded one. */
  planned?: PlannedWorkflow | null;
  /**
   * The call selected on the page, which the Topology tab shows too; its card is ringed. Given,
   * the page owns the selection and is told of every change; absent, the graph keeps its own.
   */
  selectedNodeId?: string | null;
  onSelectCall?: (nodeId: string | null) => void;
  /** The qubit or coupling selected on the page, ringed on every matrix card. */
  selectedTarget?: string | null;
  onSelectTarget?: (target: string | null) => void;
  /** The matrix filter, owned by the page when given. */
  matrixQuery?: string;
  onMatrixQueryChange?: (query: string) => void;
  failedOnly?: boolean;
  onFailedOnlyChange?: (failedOnly: boolean) => void;
  /** MUX groups from the chip topology, for MUX-based qubit filtering. */
  muxGroups?: readonly MuxQubitGroup[];
}

/**
 * Whether the Planned workflow toggle adds information beyond the Actual graph: true when the run
 * spans multiple segments (barriers, backend switches, other executions), has a filter or barrier
 * that no recorded task shows, references a different execution, or has not recorded its first
 * task yet.
 */
function hasMeaningfulPlan(
  planned: PlannedWorkflow | null,
  executionId: string,
  hasRecordedNodes: boolean,
): boolean {
  if (!planned) return false;
  const { segments } = planned.overview;
  if (segments.length === 0) return false;
  if (segments.length > 1 || !hasRecordedNodes) return true;
  const [{ execution_id, steps }] = segments;
  return execution_id !== executionId || steps.some(({ kind }) => kind !== "calibration");
}

/**
 * Execution task graph with fullscreen support, drawn from the aggregated graph: one node per
 * planned call, whose tasks are listed when it is selected. Once the execution's tasks are known,
 * each call's node carries a matrix of its targets, one cell per qubit in the same place on every
 * node, that the toolbar filters on all of them at once. The individual view reads the full
 * execution, so it is requested only once the user opens it. Selecting a task opens its result in
 * the same preview sidebar the Task Results page uses. The calls of a step can be collapsed into
 * one node.
 *
 * This is what was recorded: a line leads from a task's recorded upstream task to it. With a
 * planned workflow the user can switch to every step of the run instead, where a line only says
 * what comes first. The two are never drawn together, as their lines mean different things.
 *
 * The selected call and target, and the matrix filter, may be the page's: then the Topology tab
 * shows the same call and target, and a reload or shared link restores them.
 */
export function ExecutionDAG({
  graph,
  pollInterval,
  planned = null,
  selectedNodeId: controlledNodeId,
  onSelectCall,
  selectedTarget: controlledTarget,
  onSelectTarget,
  matrixQuery: controlledQuery,
  onMatrixQueryChange,
  failedOnly: controlledFailedOnly,
  onFailedOnlyChange,
  muxGroups = [],
}: ExecutionDAGProps) {
  const executionId = graph.execution_id;
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [viewModeChoice, setViewModeChoice] = useState<DagViewMode>("grouped");
  const [focusedQid, setFocusedQid] = useState<string | null>(null);
  const [openNodeId, setOpenNodeId] = useState<string | null>(null);
  const [panelView, setPanelView] = useState<NodeTaskView>({ status: null, page: 0 });
  const [isLocked, setIsLocked] = useState(false);
  const [sourceChoice, setSourceChoice] = useState<DagSource>("actual");
  const [collapsedChoice, setCollapsedChoice] = useState(NO_STEPS);
  const [fitRequest, setFitRequest] = useState<DagFitRequest | null>(null);
  const [matrixHover, setMatrixHover] = useState<{ nodeId: string; hit: MatrixCellHit } | null>(
    null,
  );
  // The call whose matrix is expanded in a dialog.
  const [expandedNodeId, setExpandedNodeId] = useState<string | null>(null);
  const [selectedNodeId, selectCall] = useOptionalControl<string | null>(
    controlledNodeId,
    onSelectCall,
    null,
  );
  const [selectedTarget, selectTarget] = useOptionalControl<string | null>(
    controlledTarget,
    onSelectTarget,
    null,
  );
  const [matrixQuery, setMatrixQuery] = useOptionalControl(
    controlledQuery,
    onMatrixQueryChange,
    "",
  );
  const [failedOnly, setFailedOnly] = useOptionalControl(
    controlledFailedOnly,
    onFailedOnlyChange,
    false,
  );

  const canShowPlanned = hasMeaningfulPlan(planned, executionId, graph.nodes.length > 0);
  const isPlanned = canShowPlanned && sourceChoice === "planned";
  const isQubitFocused = !isPlanned && focusedQid !== null;
  // The plan is laid out only while it is drawn.
  const plannedView = usePlannedWorkflow(isPlanned ? planned : null, executionId);
  const graphTasks = useBrowseExecutionGraph(executionId, MATRIX_TASKS_PARAMS, {
    enabled: graph.aggregated && !isPlanned,
    refetchInterval: pollInterval,
  });
  const qubitResults = useBrowseTaskResultList(
    {
      execution_id: executionId,
      qid: focusedQid ?? undefined,
      sort_order: "asc",
      limit: 500,
      include_counts: false,
    },
    {
      enabled: isQubitFocused,
      refetchInterval: pollInterval,
    },
  );
  const qubitTasks = isQubitFocused
    ? (qubitResults.data?.data.items ?? NO_QUBIT_TASKS)
    : NO_QUBIT_TASKS;
  const wantsIndividual =
    !isQubitFocused &&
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

  const isMatrixView = isGrouped && !isPlanned && !isQubitFocused;
  const matrixTasks = graphTasks.data?.data.tasks;
  const matrix = useMemo(
    () => (isMatrixView && matrixTasks ? buildQubitMatrix(matrixTasks) : null),
    [isMatrixView, matrixTasks],
  );
  const visibility = useMemo(
    () => (matrix ? matrixVisibility(matrix, matrixQuery, failedOnly, muxGroups) : null),
    [matrix, matrixQuery, failedOnly, muxGroups],
  );
  const onHoverCell = useCallback((nodeId: string, hit: MatrixCellHit | null) => {
    // Leaving one card must not clear the cell the pointer has already entered on another.
    setMatrixHover((current) =>
      hit ? { nodeId, hit } : current?.nodeId === nodeId ? null : current,
    );
  }, []);
  // A cell opens its task, and makes its call and qubit the page's selection.
  const onSelectCell = useCallback(
    (nodeId: string, cell: MatrixCell) => {
      setSelectedTaskId(cell.taskId);
      selectCall(nodeId);
      selectTarget(cell.qid);
    },
    [selectCall, selectTarget],
  );
  const hoveredQid = matrixHover?.hit.cell.qid ?? null;
  // The hover tooltip of a card must not linger under the dialog, or over the page once it closes.
  const expandNode = useCallback((nodeId: string) => {
    setExpandedNodeId(nodeId);
    setMatrixHover(null);
  }, []);
  const closeExpanded = useCallback(() => {
    setExpandedNodeId(null);
    setMatrixHover(null);
  }, []);
  // The cards' thumbnails and the hover preview share one figure cache, bound to this scope.
  const figureScope = useOptionalResultScope();
  useFigureCacheScope(figureScope);
  const matrixCards = useMemo(
    (): MatrixCardContextValue | null =>
      matrix && {
        matrix,
        visibility,
        hoveredQid,
        selectedQid: selectedTarget,
        selectedTaskId,
        figureScopeKey: figureScope.key,
        onHoverCell,
        onSelectCell,
        onExpandNode: expandNode,
      },
    [
      matrix,
      visibility,
      hoveredQid,
      selectedTarget,
      selectedTaskId,
      figureScope.key,
      onHoverCell,
      onSelectCell,
      expandNode,
    ],
  );
  const failedCells = useMemo(() => failedMatrixCells(callNodes, matrix), [callNodes, matrix]);
  // The calls the dialog steps through: those drawn as a matrix card.
  const matrixCalls = useMemo(
    () => (matrix ? callNodes.filter(({ node_id }) => matrix.byNode.has(node_id)) : NO_CALLS),
    [callNodes, matrix],
  );
  // Derived, so a plan or a collapsed step closes the dialog without a state reset.
  const expandedNode = matrixCalls.find(({ node_id }) => node_id === expandedNodeId) ?? null;

  const groupedSlot = matrix ? MATRIX_LAYOUT : GROUPED_LAYOUT;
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
    groupedSlot,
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
    TASK_LAYOUT,
  );

  const qubitLayout = useStableDagLayout(
    useMemo(
      () =>
        dagTopologyKey(
          qubitTasks.map((task) => task.task_id),
          qubitTaskEdges(qubitTasks, graph.edges),
        ),
      [qubitTasks, graph.edges],
    ),
    TASK_LAYOUT,
  );

  const openNode = isMatrixView
    ? (callNodes.find((node) => node.node_id === openNodeId) ?? null)
    : null;
  const openGroup = useCallback(
    (nodeId: string, status: string | null) => {
      setOpenNodeId(nodeId);
      setPanelView({ status, page: 0 });
      selectCall(nodeId);
    },
    [selectCall],
  );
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
    setFocusedQid(null);
    setSelectedTaskId(null);
    setExpandedNodeId(null);
    closeGroup();
  };
  const focusQubit = useCallback((qid: string) => {
    setFocusedQid(qid);
    setOpenNodeId(null);
    setExpandedNodeId(null);
    setSelectedTaskId(null);
  }, []);
  const clearQubitFocus = useCallback(() => {
    setFocusedQid(null);
    setSelectedTaskId(null);
  }, []);

  const progress = useMemo((): DagProgress => {
    const drawn = [...callNodes, ...collapsedSteps.flatMap(({ nodes: calls }) => calls)];
    return {
      failed: drawn.reduce((sum, node) => sum + node.failed, 0),
      running: drawn.reduce((sum, node) => sum + node.running, 0),
      completed: drawn.reduce((sum, node) => sum + node.completed, 0),
      total: drawn.reduce((sum, node) => sum + node.total, 0),
    };
  }, [callNodes, collapsedSteps]);

  // The navigator steps through the drawn calls and the failed cells, and centers what it picks.
  const navigator = useMemo((): DagNavigatorState | null => {
    if (!isMatrixView || callNodes.length <= 1) return null;
    const failedPosition = failedCells.findIndex(({ cell }) => cell.taskId === selectedTaskId);
    return {
      calls: callNodes.map(({ node_id, label }) => ({ id: node_id, label })),
      activeId: selectedNodeId,
      onSelect: (nodeId) => {
        selectCall(nodeId);
        setFitRequest({ nodeIds: [nodeId] });
      },
      failedCount: failedCells.length,
      failedPosition: failedPosition === -1 ? null : failedPosition + 1,
      onJumpFailed: () => {
        const next = failedCells[(failedPosition + 1) % failedCells.length];
        if (!next) return;
        onSelectCell(next.nodeId, next.cell);
        setFitRequest({ nodeIds: [next.nodeId] });
      },
    };
  }, [
    isMatrixView,
    callNodes,
    failedCells,
    selectedTaskId,
    selectedNodeId,
    selectCall,
    onSelectCell,
  ]);

  const highlightedId = isGrouped && !isQubitFocused ? openNode?.node_id : selectedTaskId;
  const nodes = useMemo((): Node[] => {
    if (isQubitFocused) {
      return qubitTasks.map((task) => ({
        id: task.task_id,
        type: "custom",
        position: qubitLayout.positionOf(task.task_id),
        data: {
          name: task.qid ? `${task.qid}-${task.task_name}` : task.task_name,
          status: task.status ?? "unknown",
          startAt: task.start_at ?? undefined,
          elapsedTime: task.elapsed_time ?? undefined,
          warnings: task.warnings,
          isSelected: task.task_id === highlightedId,
        } satisfies NodeData,
        ...TASK_NODE_SIZE,
      }));
    }
    if (!isGrouped) {
      return drawnTasks.map((task) => ({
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
      }));
    }
    const terminal = (id: string, kind: TerminalNodeData["kind"]): Node<TerminalNodeData> => ({
      id,
      type: TERMINAL_NODE_TYPE,
      position: groupedLayout.positionOf(id),
      data: { kind, status: terminalStatus(progress) },
      ...TERMINAL_NODE_SIZE,
    });
    return [
      terminal(DAG_START_ID, "start"),
      ...callNodes.map((node) => {
        // A call without targets keeps its compact node, in the middle of a matrix card's slot.
        const size = matrix?.byNode.has(node.node_id) ? MATRIX_NODE_SIZE : GROUP_NODE_SIZE;
        return {
          id: node.node_id,
          type: GROUP_NODE_TYPE,
          position: centeredIn(groupedLayout.positionOf(node.node_id), groupedSlot, size),
          data: {
            node,
            isSelected: node.node_id === highlightedId,
            isActive: node.node_id === selectedNodeId,
            onShowFailed: showFailed,
          } satisfies GroupNodeData,
          ...size,
        };
      }),
      ...collapsedSteps.map((step) => ({
        id: step.nodeId,
        type: STEP_NODE_TYPE,
        position: centeredIn(groupedLayout.positionOf(step.nodeId), groupedSlot, GROUP_NODE_SIZE),
        data: { step: summarizeDagStep(step) } satisfies StepNodeData,
        ...GROUP_NODE_SIZE,
      })),
      terminal(DAG_END_ID, "end"),
    ];
  }, [
    isQubitFocused,
    qubitTasks,
    qubitLayout,
    isGrouped,
    callNodes,
    collapsedSteps,
    drawnTasks,
    groupedLayout,
    groupedSlot,
    individualLayout,
    highlightedId,
    selectedNodeId,
    showFailed,
    matrix,
    progress,
  ]);
  const { edges } = isQubitFocused ? qubitLayout : isGrouped ? groupedLayout : individualLayout;
  const runningNodeIds = isQubitFocused
    ? qubitTasks.filter((task) => task.status === "running").map((task) => task.task_id)
    : isGrouped
      ? [
          ...callNodes.filter((node) => node.running > 0).map((node) => node.node_id),
          ...collapsedSteps
            .filter((step) => step.nodes.some((node) => node.running > 0))
            .map(({ nodeId }) => nodeId),
        ]
      : drawnTasks.filter((task) => task.status === "running").map((task) => task.task_id);

  let hint: ReactNode = null;
  if (isQubitFocused) {
    if (qubitResults.isError) {
      hint = <span role="alert">Could not load Q{focusedQid} tasks</span>;
    } else if (qubitResults.isLoading) {
      hint = <span role="status">Loading Q{focusedQid} DAG…</span>;
    } else if (qubitTasks.length === 0) {
      hint = <span role="status">No tasks recorded for Q{focusedQid}</span>;
    }
  } else if (!isPlanned && viewMode === "individual" && isGrouped) {
    hint = individual.isError ? (
      <span role="alert">Could not load the individual tasks</span>
    ) : (
      <span role="status">Loading individual tasks…</span>
    );
  }

  const handleNodeClick = (node: Node) => {
    if (isPlanned || node.type === TERMINAL_NODE_TYPE) return;
    if (node.type === GROUP_NODE_TYPE) {
      openGroup(node.id, null);
    } else if (node.type === STEP_NODE_TYPE) {
      const step = steps.find(({ nodeId }) => nodeId === node.id);
      if (step) toggleStep(step);
    } else {
      setSelectedTaskId(node.id);
    }
  };

  const sourceToggle = canShowPlanned ? (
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

      {steps.length > 1 && isMatrixView && (
        <DagStepControls
          steps={steps}
          collapsedIds={collapsedIds}
          onToggle={toggleStep}
          onToggleAll={toggleAllSteps}
        />
      )}

      {/* Below the page header and error log, the whole canvas with its bottom controls fits
          above the fold of a 900px tall window. */}
      <div className={isFullscreen ? "flex-1 min-h-0" : "h-[calc(100vh-17.5rem)] min-h-[460px]"}>
        <ReactFlowProvider>
          {/* The matrix cards follow the flow's zoom and pan for their thumbnails. */}
          <FlowViewportBridge>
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
              <MatrixCardContext.Provider value={matrixCards}>
                <ExecutionFlowCanvas
                  // Each view has its own layout, so it opens fitted instead of at another's
                  // viewport; the matrix cards, three times as tall, open fitted as well.
                  key={
                    isPlanned
                      ? "planned"
                      : isQubitFocused
                        ? `qubit-${focusedQid}`
                        : isGrouped
                          ? matrix
                            ? "matrix"
                            : "grouped"
                          : "individual"
                  }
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
                      {graph.aggregated && !isPlanned && !isQubitFocused && !individualDisabled && (
                        // Past the individual view's cap, only the grouped view is drawn: a toggle
                        // with one choice would only take up the toolbar.
                        <DagViewModeToggle viewMode={viewMode} onChange={setViewModeChoice} />
                      )}
                      {isQubitFocused && (
                        <DagQubitFocusChip qid={focusedQid} onClear={clearQubitFocus} />
                      )}
                      {matrix && (
                        <DagMatrixFilter
                          query={matrixQuery}
                          onQueryChange={setMatrixQuery}
                          qubitCount={matrix.qids.length}
                          matchedCount={
                            matrixCards?.visibility
                              ? matrixCards.visibility.filter(Boolean).length
                              : null
                          }
                          failedCount={matrix.failedQids.size}
                          failedOnly={failedOnly}
                          onFailedOnlyChange={setFailedOnly}
                          muxGroups={muxGroups}
                        />
                      )}
                    </>
                  }
                  hint={hint}
                  legend={isPlanned ? <PlannedWorkflowLegend /> : undefined}
                  navigator={navigator}
                  fitRequest={fitRequest}
                  openingNodeIds={isPlanned ? plannedView.openingNodeIds : null}
                />
              </MatrixCardContext.Provider>
              {matrix && matrixHover && (
                // A quick look at the cell's figure; a click opens the task in the sidebar.
                <MatrixCellHoverPreview
                  hit={matrixHover.hit}
                  nodeId={matrixHover.nodeId}
                  matrix={matrix}
                  visibility={visibility}
                  callNodes={callNodes}
                />
              )}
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
          </FlowViewportBridge>
        </ReactFlowProvider>
      </div>

      {matrix && (
        // Outside the flow, so the dialog's matrix is drawn unzoomed at its own size.
        <ExecutionMatrixModal
          node={expandedNode}
          calls={matrixCalls}
          onSelectNode={setExpandedNodeId}
          onClose={closeExpanded}
          matrix={matrix}
          visibility={visibility}
          query={matrixQuery}
          onQueryChange={setMatrixQuery}
          failedOnly={failedOnly}
          onFailedOnlyChange={setFailedOnly}
          muxGroups={muxGroups}
          selectedQid={selectedTarget}
          figureScopeKey={figureScope.key}
          onSelectCell={onSelectCell}
          onFocusQid={focusQubit}
        />
      )}

      <TaskResultPreviewSidebar
        taskId={selectedTaskId}
        onClose={() => setSelectedTaskId(null)}
        showExecutionLink={false}
        onFocusQid={focusQubit}
      />
    </div>
  );
}
