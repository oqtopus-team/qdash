import { isRecord } from "./executionRuntimeNote";
import { type TopologyMode, topologyEntityId } from "./executionTopologyTasks";

/** The targets a planner left out for one reason. */
export interface ExcludedReasonGroup {
  reason: string;
  targets: string[];
}

/** The targets one calibration step ran on, as the planner decided and the engine recorded. */
export interface StepTargetPlan {
  stepKey: string;
  planner: string | null;
  directionality: string | null;
  selected: string[];
  /** Largest group first. */
  excluded: ExcludedReasonGroup[];
  excludedCount: number;
  /** Groups that ran one after another, or null when the order was left to the scheduler. */
  orderingGroupCount: number | null;
  /** Targets per hint, largest first, or null when the execution recorded no hints. */
  batchHints: [hint: string, count: number][] | null;
  /** The planner's other settings as short text. */
  metadata: [name: string, value: string][];
}

const UNKNOWN_REASON = "No reason recorded";
/** Metadata shown in a place of its own instead of among the other settings. */
const NAMED_METADATA = new Set(["planner", "planner_name", "directionality", "direction"]);

export function isText(value: unknown): value is string {
  return typeof value === "string" && value !== "";
}

function firstText(...values: unknown[]): string | null {
  return values.find(isText) ?? null;
}

/** A setting on one line; a list can name a thousand targets, so only its length is told. */
function settingText(value: unknown): string | null {
  if (Array.isArray(value)) return `${value.length} ${value.length === 1 ? "item" : "items"}`;
  if (isRecord(value)) {
    const { length } = Object.keys(value);
    return `${length} ${length === 1 ? "entry" : "entries"}`;
  }
  return value === null || value === undefined ? null : String(value);
}

export function compareTargetId(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true });
}

export function readExcluded(value: unknown): ExcludedReasonGroup[] {
  const byReason = new Map<string, string[]>();
  for (const entry of Array.isArray(value) ? value : []) {
    if (!isRecord(entry) || !isText(entry.target)) continue;
    const reason = firstText(entry.reason) ?? UNKNOWN_REASON;
    const targets = byReason.get(reason);
    if (targets) targets.push(entry.target);
    else byReason.set(reason, [entry.target]);
  }
  return Array.from(byReason, ([reason, targets]) => ({
    reason,
    targets: targets.sort(compareTargetId),
  })).sort((first, second) => second.targets.length - first.targets.length);
}

function readBatchHints(value: unknown): [string, number][] | null {
  if (!isRecord(value)) return null;
  const counts = new Map<string, number>();
  for (const hint of Object.values(value)) {
    if (isText(hint)) counts.set(hint, (counts.get(hint) ?? 0) + 1);
  }
  return [...counts].sort(([, first], [, second]) => second - first);
}

function readPlan(stepKey: string, plan: unknown): StepTargetPlan | null {
  if (!isRecord(plan) || !Array.isArray(plan.selected_targets)) return null;
  const metadata = isRecord(plan.metadata) ? plan.metadata : {};
  const excluded = readExcluded(plan.excluded);
  return {
    stepKey,
    planner: firstText(metadata.planner, metadata.planner_name),
    directionality: firstText(metadata.directionality, metadata.direction),
    selected: plan.selected_targets.filter(isText).sort(compareTargetId),
    excluded,
    excludedCount: excluded.reduce((total, { targets }) => total + targets.length, 0),
    orderingGroupCount: Array.isArray(plan.ordering_groups) ? plan.ordering_groups.length : null,
    batchHints: readBatchHints(plan.batch_hints),
    metadata: Object.entries(metadata).flatMap(([name, value]) => {
      const text = NAMED_METADATA.has(name) ? null : settingText(value);
      return text === null ? [] : [[name, text] as [string, string]];
    }),
  };
}

/** Reads `note.target_plan`, one plan per step; empty when the execution recorded none. */
export function readTargetPlans(note: unknown): StepTargetPlan[] {
  const plans = isRecord(note) ? note.target_plan : null;
  if (!isRecord(plans)) return [];
  return Object.entries(plans).flatMap(([stepKey, plan]) => readPlan(stepKey, plan) ?? []);
}

/**
 * The plan of the step a call ran in. A call without a recorded step belongs to the only plan
 * there is; with several, which one planned it is unknown.
 */
export function targetPlanOfStep(
  plans: readonly StepTargetPlan[],
  stepId: string | null | undefined,
): StepTargetPlan | null {
  if (stepId) return plans.find((plan) => plan.stepKey === stepId) ?? null;
  return plans.length === 1 ? plans[0] : null;
}

/** A target as it was recorded, with why the planner left it out. */
export interface PlanExclusion {
  target: string;
  reason: string;
}

/** A step's plan by the entities the topology draws, for lookups while drawing. */
export interface TargetPlanEntities {
  selected: ReadonlySet<string>;
  /** Both directions of a coupling share an entity, so one can be selected and the other not. */
  excluded: ReadonlyMap<string, readonly PlanExclusion[]>;
}

/** Null when the plan names no target of the mode, such as a coupling step's plan for qubits. */
export function targetPlanEntities(
  plan: StepTargetPlan,
  mode: TopologyMode,
): TargetPlanEntities | null {
  const selected = new Set<string>();
  for (const target of plan.selected) {
    const id = topologyEntityId(target, mode);
    if (id) selected.add(id);
  }
  const excluded = new Map<string, PlanExclusion[]>();
  for (const { reason, targets } of plan.excluded) {
    for (const target of targets) {
      const id = topologyEntityId(target, mode);
      if (!id) continue;
      const exclusions = excluded.get(id);
      if (exclusions) exclusions.push({ target, reason });
      else excluded.set(id, [{ target, reason }]);
    }
  }
  return selected.size > 0 || excluded.size > 0 ? { selected, excluded } : null;
}
