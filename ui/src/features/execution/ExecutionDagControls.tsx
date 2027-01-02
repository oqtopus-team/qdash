import { useEffect, useId, type ReactNode } from "react";

import {
  Boxes,
  ChevronLeft,
  ChevronRight,
  ChevronsUpDown,
  Filter,
  GitBranch,
  LocateFixed,
  Map as MapIcon,
  Workflow,
  X,
} from "lucide-react";

import { useSearchTextInput } from "@/hooks/url-state/useSearchTextInput";

import type { DagStep } from "./executionDagSteps";
import type { MuxQubitGroup } from "./executionQubitFilter";

export type DagViewMode = "grouped" | "individual";
/**
 * What the graph draws: the recorded tasks with their recorded upstream tasks, or the run's
 * workflow as planned. Never both.
 */
export type DagSource = "actual" | "planned";

/** One of two or more exclusive choices over the canvas, matching QDash's segmented ViewSwitch. */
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
      className={`inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-[calc(var(--radius-field)-2px)] px-2 text-xs font-medium transition-colors [&>svg]:size-3.5 [&>svg]:shrink-0 ${
        pressed
          ? "bg-base-100 text-base-content shadow-xs"
          : "text-base-content/60 hover:text-base-content"
      }`}
      {...props}
    >
      {children}
    </button>
  );
}

/** Grouped and individual view buttons; offered only while the individual view can be drawn. */
export function DagViewModeToggle({
  viewMode,
  onChange,
}: {
  viewMode: DagViewMode;
  onChange: (mode: DagViewMode) => void;
}) {
  return (
    <div
      role="group"
      aria-label="Graph view"
      className="inline-flex items-center gap-0.5 rounded-field bg-base-200/80 p-0.5"
    >
      <ToggleButton pressed={viewMode === "grouped"} onClick={() => onChange("grouped")}>
        <Boxes aria-hidden="true" />
        Grouped
      </ToggleButton>
      <ToggleButton pressed={viewMode === "individual"} onClick={() => onChange("individual")}>
        <Workflow aria-hidden="true" />
        Individual
      </ToggleButton>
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
    <div
      role="group"
      aria-label="Graph source"
      className="inline-flex items-center gap-0.5 rounded-field bg-base-200/80 p-0.5"
    >
      <ToggleButton
        pressed={source === "actual"}
        title="Recorded tasks of this execution, each joined to its recorded upstream task"
        onClick={() => onChange("actual")}
      >
        <GitBranch aria-hidden="true" />
        Actual
      </ToggleButton>
      <ToggleButton
        pressed={source === "planned"}
        title="Every step of the run's workflow, started or not"
        onClick={() => onChange("planned")}
      >
        <MapIcon aria-hidden="true" />
        Planned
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
      className="flex max-h-16 shrink-0 flex-wrap items-center gap-1 overflow-y-auto border-b border-base-300/60 bg-base-100 px-3 py-1.5"
    >
      <button
        type="button"
        className="btn btn-ghost btn-xs"
        onClick={() => onToggleAll(!allCollapsed)}
      >
        {allCollapsed ? "Expand all steps" : "Collapse all steps"}
      </button>
      <span className="mx-1 h-3.5 w-px bg-base-300" aria-hidden="true" />
      {steps.map((step) => {
        const isExpanded = !collapsedIds.has(step.stepId);
        return (
          <button
            key={step.stepId}
            type="button"
            aria-expanded={isExpanded}
            className="btn btn-ghost btn-xs max-w-52 font-normal"
            title={`${step.stepId} (${step.nodes.length} ${step.nodes.length === 1 ? "call" : "calls"})`}
            onClick={() => onToggle(step)}
          >
            <ChevronRight
              data-icon="inline-start"
              className={`transition-transform ${isExpanded ? "rotate-90" : ""}`}
              aria-hidden="true"
            />
            <span className="truncate">{step.stepId}</span>
            <span className="text-base-content/50 tabular-nums">{step.nodes.length}</span>
          </button>
        );
      })}
    </div>
  );
}

/** The qubit whose own graph is drawn, with the way back to the whole execution. */
export function DagQubitFocusChip({ qid, onClear }: { qid: string; onClear: () => void }) {
  return (
    <span className="badge badge-primary badge-soft badge-sm gap-1 font-mono">
      Q{qid}
      <button
        type="button"
        className="btn btn-ghost btn-xs btn-circle h-4 min-h-0 w-4 p-0"
        aria-label="Clear qubit DAG filter"
        title="Back to all qubits"
        onClick={onClear}
      >
        <X className="h-3 w-3" aria-hidden="true" />
      </button>
    </span>
  );
}

/**
 * One input that narrows the matrix on every card to the qubits or MUXes it names, and, only
 * while some qubit has failed, a button that keeps the failed qubits alone.
 */
export function DagMatrixFilter({
  query,
  onQueryChange,
  qubitCount,
  matchedCount,
  failedCount,
  failedOnly,
  onFailedOnlyChange,
  muxGroups = [],
}: {
  query: string;
  onQueryChange: (query: string) => void;
  /** How many targets the execution ran on; the presets fit the chip. */
  qubitCount: number;
  /** How many targets match the active filter, or null when no filter is active. */
  matchedCount: number | null;
  /** How many qubits failed in any step. */
  failedCount: number;
  failedOnly: boolean;
  onFailedOnlyChange: (failedOnly: boolean) => void;
  /** MUX groups declared by the chip topology; empty when the chip has no MUX grouping. */
  muxGroups?: readonly MuxQubitGroup[];
}) {
  const presetsId = useId();
  // The query may live in the URL, which the router writes after the change event returns.
  const queryInput = useSearchTextInput(query, onQueryChange);
  const firstMux = muxGroups[0];
  return (
    <div className="flex items-center gap-1.5">
      <label className="input input-xs flex w-40 items-center gap-1.5">
        <Filter className="h-3 w-3 shrink-0 opacity-45" aria-hidden="true" />
        <input
          type="text"
          list={presetsId}
          {...queryInput}
          placeholder={firstMux ? `0-15, mux${firstMux.muxId}, Q4…` : "0-15, Q4…"}
          aria-label={firstMux ? "Filter qubits or MUX" : "Filter qubits"}
          className="min-w-0 grow"
        />
        {query && (
          <button
            type="button"
            className="btn btn-ghost btn-xs btn-circle h-4 min-h-0 w-4 p-0"
            aria-label="Clear qubit filter"
            onClick={() => onQueryChange("")}
          >
            <X className="h-3 w-3" aria-hidden="true" />
          </button>
        )}
      </label>
      <datalist id={presetsId}>
        {firstMux && <option value={`mux${firstMux.muxId}`}>MUX {firstMux.muxId}</option>}
        {qubitCount > 16 && <option value="0-15">Q0–Q15</option>}
        {qubitCount > 64 && <option value="0-63">Q0–Q63</option>}
      </datalist>
      {failedCount > 0 && (
        <button
          type="button"
          aria-pressed={failedOnly}
          className={`btn btn-xs btn-error ${failedOnly ? "" : "btn-soft"}`}
          title="Only the qubits with a failed task"
          onClick={() => onFailedOnlyChange(!failedOnly)}
        >
          {failedCount} failed
        </button>
      )}
      {matchedCount !== null && (
        <span role="status" className="font-mono text-xs tabular-nums text-base-content/60">
          {matchedCount === 0
            ? "No matching qubits"
            : `${matchedCount.toLocaleString("en-US")} / ${qubitCount.toLocaleString("en-US")}`}
        </span>
      )}
    </div>
  );
}

/** The button that centers the running nodes; a locked canvas already shows every node. */
export function DagFocusRunningButton({
  onFocus,
  disabled,
}: {
  onFocus: () => void;
  disabled: boolean;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onFocus}
      className="btn btn-ghost btn-xs"
      title="Center the running tasks"
    >
      <LocateFixed data-icon="inline-start" aria-hidden="true" />
      Focus running
    </button>
  );
}

/** One call of the graph, as the navigator lists it. */
interface DagNavigatorCall {
  id: string;
  label: string;
}

/** Whether a key press belongs to the element it was typed into rather than the page. */
function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    target instanceof HTMLInputElement ||
    target instanceof HTMLTextAreaElement ||
    target instanceof HTMLSelectElement
  );
}

/** What the graph tells the navigator: its calls, the selection, and the failed tasks. */
export interface DagNavigatorState {
  calls: readonly DagNavigatorCall[];
  /** The selected call, or null for none. */
  activeId: string | null;
  onSelect: (id: string) => void;
  /** How many tasks failed; the failed jump is offered only while there are any. */
  failedCount: number;
  /** One-based place of the selected task among the failed ones, or null when it is not one. */
  failedPosition: number | null;
  onJumpFailed: () => void;
}

/**
 * A slim bar over the recorded graph that steps through its calls, in the order they were drawn,
 * and jumps to the next failed task or to the running ones. `[` and `]` step as well, except while
 * typing in a field.
 */
export function DagTaskNavigator({
  calls,
  activeId,
  onSelect,
  failedCount,
  failedPosition,
  onJumpFailed,
  hasRunning,
  onFocusRunning,
  isLocked,
}: DagNavigatorState & {
  hasRunning: boolean;
  onFocusRunning: () => void;
  isLocked: boolean;
}) {
  const activeIndex = calls.findIndex(({ id }) => id === activeId);
  const count = calls.length;
  const step = (direction: 1 | -1) => {
    if (count === 0) return;
    const next =
      activeIndex === -1
        ? direction === 1
          ? 0
          : count - 1
        : (activeIndex + direction + count) % count;
    onSelect(calls[next].id);
  };

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      if (event.key !== "[" && event.key !== "]") return;
      if (isTypingTarget(event.target)) return;
      event.preventDefault();
      step(event.key === "]" ? 1 : -1);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  return (
    <div
      role="toolbar"
      aria-label="Task navigator"
      className="flex items-center gap-1 rounded-full border border-base-300/80 bg-base-100/90 px-1.5 py-1 shadow-md backdrop-blur-md"
    >
      <button
        type="button"
        className="btn btn-ghost btn-xs btn-circle h-7 w-7 shrink-0"
        aria-label="Previous call"
        title="Previous call ( [ )"
        onClick={() => step(-1)}
      >
        <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
      </button>
      <div className="relative flex w-48 shrink-0 items-center">
        <select
          className="h-7 w-full cursor-pointer appearance-none truncate rounded-full bg-base-200/70 pl-3 pr-7 text-xs font-medium text-base-content transition-colors hover:bg-base-200 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/50"
          aria-label="Jump to task call"
          value={activeIndex === -1 ? "" : activeId!}
          onChange={(event) => {
            if (event.target.value) onSelect(event.target.value);
          }}
        >
          {activeIndex === -1 && (
            <option value="" disabled>
              Select a call
            </option>
          )}
          {calls.map(({ id, label }) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <ChevronsUpDown
          className="pointer-events-none absolute right-2.5 h-3 w-3 text-base-content/50"
          aria-hidden="true"
        />
      </div>
      <span className="w-10 shrink-0 text-center font-mono text-[11px] tabular-nums text-base-content/55">
        {activeIndex === -1 ? "–" : activeIndex + 1}/{count}
      </span>
      <button
        type="button"
        className="btn btn-ghost btn-xs btn-circle h-7 w-7 shrink-0"
        aria-label="Next call"
        title="Next call ( ] )"
        onClick={() => step(1)}
      >
        <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
      </button>
      {failedCount > 0 && (
        <>
          <span className="mx-0.5 h-4 w-px shrink-0 bg-base-300/80" aria-hidden="true" />
          <button
            type="button"
            className="btn btn-ghost btn-xs h-7 min-w-28 shrink-0 justify-center gap-1.5 px-2.5 font-medium tabular-nums text-error hover:bg-error/10"
            title="Open the next failed task"
            onClick={onJumpFailed}
          >
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-error" aria-hidden="true" />
            {failedPosition === null
              ? `Next failed (${failedCount})`
              : `Failed ${failedPosition}/${failedCount}`}
          </button>
        </>
      )}
      {hasRunning && (
        <>
          <span className="mx-0.5 h-4 w-px shrink-0 bg-base-300/80" aria-hidden="true" />
          <DagFocusRunningButton onFocus={onFocusRunning} disabled={isLocked} />
        </>
      )}
    </div>
  );
}

function LegendLine({ className }: { className: string }) {
  return <span aria-hidden="true" className={`inline-block w-7 shrink-0 ${className}`} />;
}

/** What the three kinds of line in the planned workflow mean. */
export function PlannedWorkflowLegend() {
  return (
    <ul aria-label="Legend" className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
      <li className="flex items-center gap-2">
        <LegendLine className="border-t-2 border-dashed border-base-content/60" />
        Each target continues on its own, without waiting for the others
      </li>
      <li className="flex items-center gap-2">
        <LegendLine className="border-t-[3px] border-dotted border-info" />
        Filter: each target goes on only if its own result passes
      </li>
      <li className="flex items-center gap-2">
        <LegendLine className="border-t-[3px] border-base-content/60" />
        Every target waits: barrier, planning or hardware mode
      </li>
    </ul>
  );
}
