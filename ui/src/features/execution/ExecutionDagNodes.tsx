import { createContext, useContext } from "react";

import { Handle, Position, type Node, type NodeProps, type NodeTypes } from "@xyflow/react";
import { ChevronsUpDown, Layers, Maximize2, TriangleAlert } from "lucide-react";

import type {
  ExecutionGraphNode,
  TaskWarning,
  WorkflowOverviewSegment,
  WorkflowOverviewStep,
} from "@/schemas";

import { AppLink } from "@/components/ui/AppLink";
import { TaskWarningsBadge, taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { filterResultText } from "@/lib/filterResult";
import { formatDateTime } from "@/lib/utils/datetime";

import { ExecutionMatrixCanvas, type MatrixCellHit } from "./ExecutionMatrixCanvas";
import type { DagStepSummary } from "./executionDagSteps";
import type { MatrixCell, QubitMatrix } from "./executionQubitMatrix";
import {
  backendChangeText,
  barrierReasonLabel,
  callLabel,
  conditionSourceText,
  conditionText,
  isBarrier,
  plannedStatusLabel,
  segmentTitle,
  skippedRunsText,
  stepCallsText,
  stepTasksText,
  targetPlanDetail,
  targetPlanText,
} from "./workflowOverview";
import { WorkflowStepIcon } from "./WorkflowStepIcon";

export const TASK_NODE_SIZE = { width: 180, height: 60 };
export const GROUP_NODE_SIZE = { width: 224, height: 84 };
export const PLANNED_STEP_NODE_SIZE = { width: 260, height: 112 };
/** A call's node once the execution's tasks are known: its header over a matrix of its targets. */
export const MATRIX_NODE_SIZE = { width: 216, height: 252 };
export const TERMINAL_NODE_SIZE = { width: 56, height: 20 };
export const GROUP_NODE_TYPE = "taskGroup";
export const STEP_NODE_TYPE = "stepGroup";
export const TERMINAL_NODE_TYPE = "terminal";
export const PLANNED_STEP_NODE_TYPE = "plannedStep";
export const SEGMENT_FRAME_NODE_TYPE = "segmentFrame";

const SELECTED_RING = "ring-2 ring-primary ring-offset-2 ring-offset-base-200";
/** The call selected on the page, when its task list is not open. */
const ACTIVE_RING = "ring-2 ring-primary/40";
/** One flat layer behind the card reads as the other tasks of the call stacked under it. */
const STACK_SHADOW =
  "shadow-[3px_3px_0_-1px_var(--color-base-100),3px_3px_0_0_var(--color-base-300)]";

/**
 * What the matrix cards of a graph share: the matrix, its filter, and the hovered and selected
 * targets.
 */
export interface MatrixCardContextValue {
  matrix: QubitMatrix;
  /** Which targets the filter keeps, by index in `matrix.qids`; null keeps them all. */
  visibility: readonly boolean[] | null;
  hoveredQid: string | null;
  /** The target selected on the page, ringed on every card. */
  selectedQid: string | null;
  selectedTaskId: string | null;
  /** The figure cache scope the cards' thumbnails are read from; null draws none. */
  figureScopeKey: string | null;
  onHoverCell: (nodeId: string, hit: MatrixCellHit | null) => void;
  onSelectCell: (nodeId: string, cell: MatrixCell) => void;
  /** Opens the call's whole matrix in a dialog, large enough for every cell's figure. */
  onExpandNode: (nodeId: string) => void;
}

/** Null while the execution's tasks are not known, when every call keeps its compact node. */
export const MatrixCardContext = createContext<MatrixCardContextValue | null>(null);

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

export interface NodeData extends Record<string, unknown> {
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

export interface GroupNodeData extends Record<string, unknown> {
  node: ExecutionGraphNode;
  /** True while this node's task list is open. */
  isSelected: boolean;
  /** True while this is the call selected on the page, which the Topology tab shows too. */
  isActive?: boolean;
  /** Opens the node's task list on its failed tasks. */
  onShowFailed: (nodeId: string) => void;
}

/** The ring of a call's node: solid while its list is open, soft while it is only selected. */
const callRing = (isSelected: boolean, isActive: boolean | undefined) =>
  isSelected ? SELECTED_RING : isActive ? ACTIVE_RING : "";

/** The step a call ran in, with the call's ID unless it is the task name above it. */
function callIdentity({ step_id, call_id, task_name }: ExecutionGraphNode): string {
  return [step_id, call_id === task_name ? null : call_id].filter(Boolean).join(" · ");
}

/** The failed count of a call, a button that lists the failed tasks and nothing else. */
function FailedCountButton({ node, onShowFailed }: Pick<GroupNodeData, "node" | "onShowFailed">) {
  return (
    <button
      type="button"
      className="badge badge-error badge-xs cursor-pointer hover:underline"
      aria-label={`${node.failed} failed, list them`}
      onClick={(event) => {
        // The node's own click would list every task.
        event.stopPropagation();
        onShowFailed(node.node_id);
      }}
    >
      {node.failed} failed
    </button>
  );
}

const formatCount = (value: number) => value.toLocaleString("en-US");

/** What a screen reader hears for a call's matrix: its name, progress, and what is failed or running. */
export function matrixLabel(node: ExecutionGraphNode): string {
  return [
    `${node.task_name} qubit matrix, ${formatCount(node.completed)} of ${formatCount(node.total)} completed`,
    node.failed > 0 && `${node.failed} failed`,
    node.running > 0 && `${node.running} running`,
  ]
    .filter(Boolean)
    .join(", ");
}

/**
 * A call's node with the matrix of its targets under its name: flat, with one layer behind it for
 * the tasks it stacks, and an error border when any failed. Its header is the button that lists
 * the tasks; a cell opens its one task.
 */
function MatrixGroupCard({
  node,
  isSelected,
  isActive,
  onShowFailed,
  cells,
  card,
}: GroupNodeData & {
  cells: readonly (MatrixCell | undefined)[];
  card: MatrixCardContextValue;
}) {
  const identity = callIdentity(node);
  const total = formatCount(node.total);
  const count = node.completed === node.total ? total : `${formatCount(node.completed)}/${total}`;
  return (
    <div
      className={`relative flex h-[252px] w-[216px] cursor-pointer flex-col rounded-box border bg-base-100 px-3 pb-2.5 pt-2.5 ${
        node.failed > 0 ? "border-error/60" : "border-base-300"
      } ${node.total > 1 ? STACK_SHADOW : ""} ${callRing(isSelected, isActive)}`}
      aria-current={isActive && !isSelected ? "true" : undefined}
    >
      <Handle type="target" position={Position.Left} />
      <div className="flex items-baseline justify-between gap-2">
        <button
          type="button"
          aria-expanded={isSelected}
          className="min-w-0 flex-1 cursor-pointer truncate text-left text-sm font-medium"
          title={identity ? `${node.label} · ${identity}` : node.label}
        >
          {node.task_name}
        </button>
        {node.elapsed_time && (
          <span className="shrink-0 font-mono text-xs tabular-nums text-base-content/55">
            <span className="sr-only">Elapsed </span>
            {node.elapsed_time}
          </span>
        )}
      </div>
      <div className="flex h-4 items-center gap-1.5 text-xs tabular-nums text-base-content/70">
        <span>{count}</span>
        {node.failed > 0 && <FailedCountButton node={node} onShowFailed={onShowFailed} />}
        <button
          type="button"
          className="btn btn-ghost btn-xs btn-square ml-auto h-5 w-5 text-base-content/50 hover:text-base-content"
          aria-label={`Expand ${node.task_name}`}
          title="Expand matrix"
          onClick={(event) => {
            // The node's own click would list every task.
            event.stopPropagation();
            card.onExpandNode(node.node_id);
          }}
        >
          <Maximize2 className="h-3 w-3" aria-hidden="true" />
        </button>
      </div>
      <div className="mt-1">
        <ExecutionMatrixCanvas
          qids={card.matrix.qids}
          cells={cells}
          visibility={card.visibility}
          hoveredQid={card.hoveredQid}
          selectedQid={card.selectedQid}
          selectedTaskId={card.selectedTaskId}
          figureScopeKey={card.figureScopeKey}
          label={matrixLabel(node)}
          onHover={(hit) => card.onHoverCell(node.node_id, hit)}
          onSelect={(cell) => card.onSelectCell(node.node_id, cell)}
        />
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

/**
 * One node for every task of a planned call. The node is a button so keyboard users can open the
 * task list: its click, from a pointer or from Enter and Space, bubbles to React Flow's
 * `onNodeClick`, which opens the list. The failed count is a button of its own beside it. Once the
 * execution's tasks are known, a call that ran on targets is drawn as a matrix card instead.
 */
const TaskGroupNode = ({ data }: NodeProps<Node<GroupNodeData>>) => {
  const { node, isSelected, isActive, onShowFailed } = data;
  const card = useContext(MatrixCardContext);
  const cells = card?.matrix.byNode.get(node.node_id);
  if (card && cells) return <MatrixGroupCard {...data} cells={cells} card={card} />;
  const identity = callIdentity(node);
  const targets = node.qid_count ?? 0;
  const showTargetCount = targets > 0 && targets !== node.total;
  return (
    <div
      className={`relative flex h-[84px] w-[224px] cursor-pointer flex-col justify-center gap-1 rounded-[var(--radius-field)] border-2 py-2 shadow-xs ${getStatusClasses(
        node.status,
      )} ${callRing(isSelected, isActive)}`}
      aria-current={isActive && !isSelected ? "true" : undefined}
    >
      <Handle type="target" position={Position.Left} />
      <button
        type="button"
        aria-expanded={isSelected}
        className="flex w-full cursor-pointer flex-col px-3 text-left"
      >
        <span className="w-full truncate text-sm font-medium" title={node.label}>
          {node.task_name}
        </span>
        {identity && (
          <span className="w-full truncate font-mono text-[11px] opacity-70" title={identity}>
            {identity}
          </span>
        )}
      </button>
      <div className="flex min-h-4 items-center gap-1.5 px-3 text-xs">
        <span className="tabular-nums">
          {node.completed}/{node.total}
          {showTargetCount && ` · ${targets}t`}
        </span>
        {node.running > 0 && (
          <span className="badge badge-info badge-xs">{node.running} running</span>
        )}
        {node.failed > 0 && <FailedCountButton node={node} onShowFailed={onShowFailed} />}
        {(node.skipped ?? 0) > 0 && (
          <span className="badge badge-ghost badge-xs">{node.skipped} skipped</span>
        )}
        {node.cancelled > 0 && (
          <span className="badge badge-neutral badge-xs">{node.cancelled} cancelled</span>
        )}
        {node.warning_count > 0 && (
          <span className="badge badge-warning badge-xs gap-0.5 px-1">
            <TriangleAlert aria-hidden="true" className="h-2.5 w-2.5" strokeWidth={2.5} />
            <span className="sr-only">{taskWarningsLabel(node.warning_count)}</span>
            <span aria-hidden="true">{node.warning_count}</span>
          </span>
        )}
        {node.elapsed_time && (
          <span className="ml-auto text-[11px] tabular-nums opacity-75">
            <span className="sr-only">Elapsed </span>
            {node.elapsed_time}
          </span>
        )}
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
};

export interface StepNodeData extends Record<string, unknown> {
  step: DagStepSummary;
}

/**
 * One node for every call of a collapsed step. Like a call's node it is a button whose click
 * bubbles to React Flow's `onNodeClick`, which expands the step.
 */
const StepGroupNode = ({ data }: NodeProps<Node<StepNodeData>>) => {
  const { step } = data;
  return (
    <div
      // The offset shadows read as a stack of calls behind the front one.
      className={`relative flex h-[84px] w-[224px] cursor-pointer flex-col justify-center gap-1 rounded-[var(--radius-field)] border-2 py-2 shadow-[4px_4px_0_-1px_var(--color-base-100),4px_4px_0_0_currentColor] ${getStatusClasses(
        step.status,
      )}`}
    >
      <Handle type="target" position={Position.Left} />
      <button
        type="button"
        aria-expanded={false}
        title={`Expand step ${step.stepId}`}
        className="flex w-full cursor-pointer flex-col px-3 text-left"
      >
        <span className="flex items-center gap-1.5 text-sm font-medium">
          <Layers className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1 truncate">{step.stepId}</span>
          <ChevronsUpDown className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        </span>
      </button>
      <div className="flex min-h-4 items-center gap-1.5 px-3 text-xs">
        <span className="tabular-nums">
          {step.completed}/{step.total}
        </span>
        <span className="opacity-70 tabular-nums">· {step.callCount} calls</span>
        {step.running > 0 && (
          <span className="badge badge-info badge-xs">{step.running} running</span>
        )}
        {step.failed > 0 && (
          <span className="badge badge-error badge-xs">{step.failed} failed</span>
        )}
        {step.skipped > 0 && (
          <span className="badge badge-ghost badge-xs">{step.skipped} skipped</span>
        )}
        {step.cancelled > 0 && (
          <span className="badge badge-neutral badge-xs">{step.cancelled} cancelled</span>
        )}
        {step.warnings > 0 && (
          <span className="badge badge-warning badge-xs gap-0.5 px-1">
            <TriangleAlert aria-hidden="true" className="h-2.5 w-2.5" strokeWidth={2.5} />
            <span className="sr-only">{taskWarningsLabel(step.warnings)}</span>
            <span aria-hidden="true">{step.warnings}</span>
          </span>
        )}
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
};

/** How far the recorded graph has come, as its End dot shows it. */
export type DagTerminalStatus = "pending" | "running" | "failed" | "completed";

export interface TerminalNodeData extends Record<string, unknown> {
  kind: "start" | "end";
  status: DagTerminalStatus;
}

const END_DOT_CLASSES: Record<DagTerminalStatus, string> = {
  pending: "bg-base-content/30",
  running: "bg-info",
  failed: "bg-error",
  completed: "bg-success",
};

/** The dot before the first task or after the last one; the End dot is colored by the outcome. */
const TerminalNode = ({ data }: NodeProps<Node<TerminalNodeData>>) => {
  const isStart = data.kind === "start";
  return (
    <div className="flex h-5 w-14 items-center gap-1.5 text-[10px] font-medium uppercase tracking-wide text-base-content/55">
      {!isStart && <Handle type="target" position={Position.Left} className="opacity-0" />}
      <span
        aria-hidden="true"
        className={`h-3 w-3 shrink-0 rounded-full ${
          isStart ? "border-2 border-base-content/40 bg-base-100" : END_DOT_CLASSES[data.status]
        }`}
      />
      <span>{isStart ? "Start" : "End"}</span>
      {isStart && <Handle type="source" position={Position.Right} className="opacity-0" />}
    </div>
  );
};

export interface PlannedStepNodeData extends Record<string, unknown> {
  step: WorkflowOverviewStep;
  segment: WorkflowOverviewSegment;
  /** Whether the execution on this page runs the step. */
  isCurrent: boolean;
  /** The page of the execution that runs the step; null for this one, or before it started. */
  href: string | null;
}

/** What a planned step does, in one line. */
function plannedStepText(step: WorkflowOverviewStep, segment: WorkflowOverviewSegment): string {
  if (isBarrier(segment)) return `${barrierReasonLabel(segment)} barrier`;
  if (step.kind === "barrier") return "Explicit barrier";
  if (step.condition) {
    const { condition } = step;
    return `${conditionText(condition)}, reads ${conditionSourceText(condition, segment)}`;
  }
  return stepCallsText(step);
}

/**
 * One step of the run's spec, whether or not it has started. A barrier is drawn as a divider, and
 * a filter as a pill that each target passes, or not, on its own.
 */
const PlannedStepNode = ({ data }: NodeProps<Node<PlannedStepNodeData>>) => {
  const { step, segment, isCurrent, href } = data;
  const barrier = isBarrier(segment) || step.kind === "barrier";
  const filter = step.kind === "filter";
  const started = segment.execution_id != null;
  const kind = plannedStepText(step, segment);
  const tasks = stepTasksText(step);
  const outcome = step.filter_result
    ? filterResultText(step.filter_result)
    : backendChangeText(segment);
  return (
    <div
      className={`relative flex h-[112px] w-[260px] flex-col justify-center px-4 py-2 shadow-xs ${
        barrier
          ? "border-x-8 border-double"
          : `border-2 ${filter ? "rounded-[2.5rem] px-6" : "rounded-[var(--radius-field)]"}`
      } ${started ? "" : "border-dashed"} ${getStatusClasses(step.status)} ${
        isCurrent ? "ring-2 ring-primary ring-offset-2 ring-offset-base-200" : ""
      }`}
    >
      <Handle type="target" position={Position.Left} />
      <span className="flex items-center gap-1.5 font-medium">
        {(barrier || filter) && <WorkflowStepIcon kind={filter ? "filter" : step.barrier_mode} />}
        <span className="truncate" title={step.name}>
          {step.index}. {step.name}
        </span>
      </span>
      <span className="truncate text-xs" title={kind}>
        {kind}
      </span>
      {outcome ? (
        <span className="truncate text-xs tabular-nums" title={outcome}>
          {outcome}
        </span>
      ) : (
        step.target_plan && (
          <span
            className="truncate text-xs tabular-nums"
            title={targetPlanDetail(step.target_plan)}
          >
            {targetPlanText(step.target_plan)}
          </span>
        )
      )}
      {tasks && (
        <span className="truncate text-xs tabular-nums" title={tasks}>
          {tasks}
        </span>
      )}
      <span className="flex items-center justify-between gap-2 text-xs">
        <span className="font-medium">{plannedStatusLabel(step.status)}</span>
        {isCurrent && <span>This execution</span>}
        {href && (
          <AppLink href={href} className="link nodrag nopan" aria-label={`Open ${step.name}`}>
            Open
          </AppLink>
        )}
      </span>
      <Handle type="source" position={Position.Right} />
    </div>
  );
};

export interface SegmentFrameNodeData extends Record<string, unknown> {
  segment: WorkflowOverviewSegment;
}

/** The outline around the steps one segment schedules together, and what it waited for. */
const SegmentFrameNode = ({ data: { segment } }: NodeProps<Node<SegmentFrameNodeData>>) => (
  <div
    className={`h-full w-full truncate rounded-box border border-base-content/20 bg-base-100/60 px-3 py-1.5 text-xs font-medium text-base-content/60 ${
      segment.boundary ? "border-l-8 border-double" : ""
    }`}
  >
    {[
      callLabel(segment),
      segmentTitle(segment),
      plannedStatusLabel(segment.status),
      segment.boundary && "planned from every earlier result",
      skippedRunsText(segment),
    ]
      .filter(Boolean)
      .join(" · ")}
  </div>
);

export const nodeTypes: NodeTypes = {
  custom: CustomNode,
  [GROUP_NODE_TYPE]: TaskGroupNode,
  [STEP_NODE_TYPE]: StepGroupNode,
  [TERMINAL_NODE_TYPE]: TerminalNode,
  [PLANNED_STEP_NODE_TYPE]: PlannedStepNode,
  [SEGMENT_FRAME_NODE_TYPE]: SegmentFrameNode,
};
