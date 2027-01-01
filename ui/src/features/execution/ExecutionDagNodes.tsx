import { Handle, Position, type Node, type NodeProps, type NodeTypes } from "@xyflow/react";
import { ChevronsUpDown, Layers, Milestone, TriangleAlert } from "lucide-react";

import type {
  ExecutionGraphNode,
  TaskWarning,
  WorkflowOverviewSegment,
  WorkflowOverviewStep,
} from "@/schemas";

import { AppLink } from "@/components/ui/AppLink";
import { TaskWarningsBadge, taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { formatDateTime } from "@/lib/utils/datetime";

import type { DagStepSummary } from "./executionDagSteps";
import {
  backendChangeText,
  barrierReasonLabel,
  callLabel,
  filterDeltaText,
  isBarrier,
  plannedStatusLabel,
  segmentTitle,
  stepCallsText,
  stepTasksText,
  targetPlanDetail,
  targetPlanText,
} from "./workflowOverview";

export const TASK_NODE_SIZE = { width: 180, height: 60 };
export const GROUP_NODE_SIZE = { width: 260, height: 112 };
export const GROUP_NODE_TYPE = "taskGroup";
export const STEP_NODE_TYPE = "stepGroup";
export const PLANNED_STEP_NODE_TYPE = "plannedStep";
export const SEGMENT_FRAME_NODE_TYPE = "segmentFrame";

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
  /** Opens the node's task list on its failed tasks. */
  onShowFailed: (nodeId: string) => void;
}

/** The step a call ran in, with the call's ID unless it is the task name above it. */
function callIdentity({ step_id, call_id, task_name }: ExecutionGraphNode): string {
  return [step_id, call_id === task_name ? null : call_id].filter(Boolean).join(" · ");
}

/**
 * One node for every task of a planned call. The node is a button so keyboard users can open the
 * task list: its click, from a pointer or from Enter and Space, bubbles to React Flow's
 * `onNodeClick`, which opens the list. The failed count is a button of its own beside it.
 */
const TaskGroupNode = ({ data }: NodeProps<Node<GroupNodeData>>) => {
  const { node, isSelected, onShowFailed } = data;
  const identity = callIdentity(node);
  const targets = node.qid_count ?? 0;
  return (
    <div
      className={`relative flex h-[112px] w-[260px] cursor-pointer flex-col justify-center gap-1 rounded-[var(--radius-field)] border-2 py-2 shadow-xs ${getStatusClasses(
        node.status,
      )} ${isSelected ? "ring-2 ring-primary ring-offset-2 ring-offset-base-200" : ""}`}
    >
      <Handle type="target" position={Position.Left} />
      <button
        type="button"
        aria-expanded={isSelected}
        className="flex w-full cursor-pointer flex-col px-4 text-left"
      >
        <span className="w-full truncate font-medium" title={node.label}>
          {node.task_name}
        </span>
        {identity && (
          <span className="w-full truncate font-mono text-xs" title={identity}>
            {identity}
          </span>
        )}
        <span className="text-sm tabular-nums">
          {node.completed}/{node.total} completed
          {targets > 0 && ` · ${targets} ${targets === 1 ? "target" : "targets"}`}
        </span>
      </button>
      <div className="flex min-h-4 items-center gap-1 px-4 text-xs">
        {node.running > 0 && (
          <span className="badge badge-info badge-xs">{node.running} running</span>
        )}
        {node.failed > 0 && (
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
        )}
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
          <span className="ml-auto tabular-nums">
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
      className={`relative flex h-[112px] w-[260px] cursor-pointer flex-col justify-center gap-1 rounded-[var(--radius-field)] border-2 py-2 shadow-[4px_4px_0_-1px_var(--color-base-100),4px_4px_0_0_currentColor] ${getStatusClasses(
        step.status,
      )}`}
    >
      <Handle type="target" position={Position.Left} />
      <button
        type="button"
        aria-expanded={false}
        title={`Expand step ${step.stepId}`}
        className="flex w-full cursor-pointer flex-col px-4 text-left"
      >
        <span className="flex items-center gap-1.5 font-medium">
          <Layers className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1 truncate">{step.stepId}</span>
          <ChevronsUpDown className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        </span>
        <span className="text-xs">
          Step · {step.callCount} {step.callCount === 1 ? "call" : "calls"}
        </span>
        <span className="text-sm tabular-nums">
          {step.completed}/{step.total} completed
        </span>
      </button>
      <div className="flex min-h-4 items-center gap-1 px-4 text-xs">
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

export interface PlannedStepNodeData extends Record<string, unknown> {
  step: WorkflowOverviewStep;
  segment: WorkflowOverviewSegment;
  /** Whether the execution on this page runs the step. */
  isCurrent: boolean;
  /** The step whose results a filter reads, as its call names it. */
  inputKey: string | null;
  /** The page of the execution that runs the step; null for this one, or before it started. */
  href: string | null;
}

/** One step of the run's spec, whether or not it has started; a barrier is drawn as a divider. */
const PlannedStepNode = ({ data }: NodeProps<Node<PlannedStepNodeData>>) => {
  const { step, segment, isCurrent, inputKey, href } = data;
  const barrier = isBarrier(segment);
  const started = segment.execution_id != null;
  const kind = barrier
    ? `${barrierReasonLabel(segment)} barrier${inputKey ? `, reads ${inputKey}` : ""}`
    : stepCallsText(step);
  const tasks = stepTasksText(step);
  const outcome = filterDeltaText(segment) ?? backendChangeText(segment);
  return (
    <div
      className={`relative flex h-[112px] w-[260px] flex-col justify-center px-4 py-2 shadow-xs ${
        barrier ? "border-x-8 border-double" : "rounded-[var(--radius-field)] border-2"
      } ${started ? "" : "border-dashed"} ${getStatusClasses(step.status)} ${
        isCurrent ? "ring-2 ring-primary ring-offset-2 ring-offset-base-200" : ""
      }`}
    >
      <Handle type="target" position={Position.Left} />
      <span className="flex items-center gap-1.5 font-medium">
        {barrier && <Milestone className="h-4 w-4 shrink-0" aria-hidden="true" />}
        <span className="truncate" title={step.name}>
          {step.index}. {step.name}
        </span>
      </span>
      <span className="truncate text-xs" title={kind}>
        {kind}
      </span>
      {barrier && outcome ? (
        <span className="truncate text-xs tabular-nums">{outcome}</span>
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

/** The outline around the steps one segment schedules together. */
const SegmentFrameNode = ({ data }: NodeProps<Node<SegmentFrameNodeData>>) => (
  <div className="h-full w-full rounded-box border border-base-content/20 bg-base-100/60 px-3 py-1.5 text-xs font-medium text-base-content/60">
    {[callLabel(data.segment), segmentTitle(data.segment)].filter(Boolean).join(" · ")} ·{" "}
    {plannedStatusLabel(data.segment.status)}
  </div>
);

export const nodeTypes: NodeTypes = {
  custom: CustomNode,
  [GROUP_NODE_TYPE]: TaskGroupNode,
  [STEP_NODE_TYPE]: StepGroupNode,
  [PLANNED_STEP_NODE_TYPE]: PlannedStepNode,
  [SEGMENT_FRAME_NODE_TYPE]: SegmentFrameNode,
};
