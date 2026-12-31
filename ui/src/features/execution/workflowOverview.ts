import type {
  TargetPlanSummaryView,
  WorkflowOverviewSegment,
  WorkflowOverviewStep,
} from "@/schemas";

/** Words for the planned states that have no execution behind them. */
const PLANNED_STATUS_LABELS: Record<string, string> = {
  pending: "not started",
  skipped: "not reached",
  not_recorded: "not recorded",
};

export function plannedStatusLabel(status: string): string {
  return PLANNED_STATUS_LABELS[status] ?? status;
}

/** Why every target waits at a barrier segment. */
const BARRIER_REASON_LABELS: Record<string, string> = {
  hardware_mode: "Hardware mode",
  transform: "Target selection",
  explicit: "Explicit",
};

export function barrierReasonLabel({ barrier_reason }: WorkflowOverviewSegment): string {
  return BARRIER_REASON_LABELS[barrier_reason] ?? barrier_reason;
}

export const isBarrier = ({ kind }: WorkflowOverviewSegment): boolean => kind === "barrier";

/** "Segment 2" for `segment-2`, and a barrier's step name. */
export function segmentTitle(segment: WorkflowOverviewSegment): string {
  if (isBarrier(segment)) return segment.steps[0]?.name ?? segment.segment_id;
  const number = /^segment-(\d+)$/.exec(segment.segment_id)?.[1];
  return number ? `Segment ${number}` : segment.segment_id;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** What a planner selected, in counts: "14 targets · 2 excluded · 3 groups in order". */
export function targetPlanText(plan: TargetPlanSummaryView): string {
  const excluded = plan.excluded_count ?? 0;
  const groups = plan.ordering_group_count ?? 0;
  const hints = plan.batch_hint_count ?? 0;
  return [
    plural(plan.selected_count, "target"),
    excluded > 0 && `${excluded} excluded`,
    groups > 0 && `${plural(groups, "group")} in order`,
    hints > 0 && plural(hints, "batch hint"),
    plan.directionality,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The counts' detail for hover text: the planner, the first targets, and why others were left out. */
export function targetPlanDetail(plan: TargetPlanSummaryView): string {
  const sample = plan.sample_selected ?? [];
  const more = plan.selected_count - sample.length;
  return [
    plan.planner && `Planner: ${plan.planner}`,
    sample.length > 0 && `Selected: ${sample.join(", ")}${more > 0 ? ` and ${more} more` : ""}`,
    ...Object.entries(plan.excluded_reasons ?? {}).map(
      ([reason, count]) => `Excluded ${count}: ${reason}`,
    ),
  ]
    .filter(Boolean)
    .join("\n");
}

/** The candidates a filter kept, or null before it ended: "16 → 12 qubits". */
export function filterDeltaText({ filter_delta }: WorkflowOverviewSegment): string | null {
  if (!filter_delta) return null;
  return `${filter_delta.before_count} → ${plural(filter_delta.after_count, "qubit")}`;
}

/** What a hardware-mode barrier sets the hardware to, or null for another segment. */
export function backendChangeText({ backend_change }: WorkflowOverviewSegment): string | null {
  if (!backend_change) return null;
  const { backend, configuration_mode, execution_mode } = backend_change;
  return [backend, configuration_mode, execution_mode].filter(Boolean).join(" · ") || null;
}

/** A step's calls, each once: the task names, or its type for a step that runs no task. */
export function stepCallsText({ task_names, step_type }: WorkflowOverviewStep): string {
  return task_names.length > 0 ? [...new Set(task_names)].join(", ") : step_type;
}
