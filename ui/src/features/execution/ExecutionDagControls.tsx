import { useId, type ReactNode } from "react";

import { Boxes, ChevronRight, GitBranch, Map as MapIcon, Workflow } from "lucide-react";

import type { DagStep } from "./executionDagSteps";

export type DagViewMode = "grouped" | "individual";
/**
 * What the graph draws: the recorded tasks with their recorded upstream tasks, or the run's
 * workflow as planned. Never both.
 */
export type DagSource = "actual" | "planned";

/** One of two or more exclusive choices over the canvas. */
function ToggleButton({
  pressed,
  children,
  ...props
}: {
  pressed: boolean;
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  title?: string;
  "aria-describedby"?: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      className={`btn btn-xs join-item ${pressed ? "btn-active" : ""}`}
      {...props}
    >
      {children}
    </button>
  );
}

/** Grouped and individual view buttons; the individual view is disabled for large executions. */
export function DagViewModeToggle({
  viewMode,
  onChange,
  individualDisabled,
  maxTasks,
}: {
  viewMode: DagViewMode;
  onChange: (mode: DagViewMode) => void;
  individualDisabled: boolean;
  /** The most tasks the individual view draws. */
  maxTasks: number;
}) {
  const reasonId = useId();
  return (
    <div className="flex items-center gap-2">
      <div role="group" aria-label="Graph view" className="join">
        <ToggleButton pressed={viewMode === "grouped"} onClick={() => onChange("grouped")}>
          <Boxes data-icon="inline-start" aria-hidden="true" />
          Grouped
        </ToggleButton>
        <ToggleButton
          pressed={viewMode === "individual"}
          aria-describedby={individualDisabled ? reasonId : undefined}
          disabled={individualDisabled}
          onClick={() => onChange("individual")}
        >
          <Workflow data-icon="inline-start" aria-hidden="true" />
          Individual
        </ToggleButton>
      </div>
      {individualDisabled && (
        <span id={reasonId} className="text-xs text-base-content/60">
          Individual view shows up to {maxTasks} tasks
        </span>
      )}
    </div>
  );
}

export function DagSourceToggle({
  source,
  onChange,
}: {
  source: DagSource;
  onChange: (source: DagSource) => void;
}) {
  return (
    <div role="group" aria-label="Graph source" className="join">
      <ToggleButton
        pressed={source === "actual"}
        title="Recorded tasks of this execution, each joined to its recorded upstream task"
        onClick={() => onChange("actual")}
      >
        <GitBranch data-icon="inline-start" aria-hidden="true" />
        Actual task dependencies
      </ToggleButton>
      <ToggleButton
        pressed={source === "planned"}
        title="Every step of the run's workflow, started or not"
        onClick={() => onChange("planned")}
      >
        <MapIcon data-icon="inline-start" aria-hidden="true" />
        Planned workflow
      </ToggleButton>
    </div>
  );
}

/** One disclosure button per step, and one for all of them. */
export function DagStepControls({
  steps,
  collapsedIds,
  onToggle,
  onToggleAll,
}: {
  steps: readonly DagStep[];
  collapsedIds: ReadonlySet<string>;
  onToggle: (step: DagStep) => void;
  onToggleAll: (collapse: boolean) => void;
}) {
  const allCollapsed = steps.every(({ stepId }) => collapsedIds.has(stepId));
  return (
    <div
      role="group"
      aria-label="Steps"
      className="mb-2 flex max-h-20 shrink-0 flex-wrap items-center gap-1 overflow-y-auto"
    >
      <button type="button" className="btn btn-xs" onClick={() => onToggleAll(!allCollapsed)}>
        {allCollapsed ? "Expand all steps" : "Collapse all steps"}
      </button>
      {steps.map((step) => {
        const isExpanded = !collapsedIds.has(step.stepId);
        return (
          <button
            key={step.stepId}
            type="button"
            aria-expanded={isExpanded}
            className="btn btn-ghost btn-xs max-w-60"
            title={step.stepId}
            onClick={() => onToggle(step)}
          >
            <ChevronRight
              data-icon="inline-start"
              className={`transition-transform ${isExpanded ? "rotate-90" : ""}`}
              aria-hidden="true"
            />
            <span className="truncate">{step.stepId}</span>
            <span className="text-base-content/60 tabular-nums">
              {step.nodes.length} {step.nodes.length === 1 ? "call" : "calls"}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function LegendLine({ dashed }: { dashed: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-block w-7 shrink-0 border-base-content/60 ${
        dashed ? "border-t-2 border-dashed" : "border-t-[3px]"
      }`}
    />
  );
}

/**
 * What a line between recorded tasks means: `upstream_id`, normally the task before it on the
 * same target.
 * Which values a task read is the parameter's lineage, which is shown elsewhere.
 */
export function TaskDependencyLegend() {
  return (
    <p className="text-xs">
      Lines show recorded upstream task dependencies, which normally follow the same target. For the
      values a task used, open Lineage under Parameter changes or in a task result.
    </p>
  );
}

/** What the two kinds of line in the planned workflow mean. */
export function PlannedWorkflowLegend() {
  return (
    <ul aria-label="Legend" className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
      <li className="flex items-center gap-2">
        <LegendLine dashed />
        Each target continues on its own, without waiting for the others
      </li>
      <li className="flex items-center gap-2">
        <LegendLine dashed={false} />
        Barrier: every target waits
      </li>
    </ul>
  );
}
