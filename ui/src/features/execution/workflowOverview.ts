import type {
  StepCondition,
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
  planning: "Planning",
  explicit: "Explicit",
};

export function barrierReasonLabel({ barrier_reason }: WorkflowOverviewSegment): string {
  return BARRIER_REASON_LABELS[barrier_reason] ?? barrier_reason;
}

/** What every target waits for where a segment was split from the one before it. */
const BOUNDARY_TEXT = {
  planning: {
    label: "Planning",
    wait: "Every target waits here while the next targets are chosen",
    frame: "planned from every earlier result",
  },
  policy: {
    label: "Policy",
    wait: "Every target waits here: the next steps run on another scheduling policy",
    frame: "on another scheduling policy",
  },
} as const;

/** How a segment's boundary reads, or null when nothing splits it from the one before it. */
export const boundaryText = ({ boundary }: WorkflowOverviewSegment) =>
  boundary ? { kind: boundary, ...BOUNDARY_TEXT[boundary] } : null;

export const isBarrier = ({ kind }: WorkflowOverviewSegment): boolean => kind === "barrier";

/**
 * The status to show for a segment. A barrier is its one step, whose tasks can fail in an execution
 * that completed; the steps of a calibration segment show theirs beside the execution's.
 */
export function segmentStatus(segment: WorkflowOverviewSegment): string {
  return isBarrier(segment) ? (segment.steps[0]?.status ?? segment.status) : segment.status;
}

/** The `session.run()` call a segment belongs to, or null when the run made only one. */
export function callLabel({ call_index }: WorkflowOverviewSegment): string | null {
  return call_index == null ? null : `Call ${call_index}`;
}

/** A step key or segment ID as its own call names it: "rabi" for `call-2:rabi`. */
function withoutCall(id: string, { call_index }: WorkflowOverviewSegment): string {
  return call_index == null ? id : id.replace(`call-${call_index}:`, "");
}

/** "Segment 2" for `segment-2`, and a barrier's step name. */
export function segmentTitle(segment: WorkflowOverviewSegment): string {
  const id = withoutCall(segment.segment_id, segment);
  if (isBarrier(segment)) return segment.steps[0]?.name ?? id;
  const number = /^segment-(\d+)$/.exec(id)?.[1];
  return number ? `Segment ${number}` : id;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** A step's own tasks, in counts: "12/16 tasks completed · 1 failed"; null before its first one. */
export function stepTasksText(step: WorkflowOverviewStep): string | null {
  const total = step.task_total ?? 0;
  if (total === 0) return null;
  const others = [
    [step.task_failed, "failed"],
    [step.task_running, "running"],
    [step.task_cancelled, "cancelled"],
    [step.task_skipped, "skipped"],
  ] as const;
  return [
    `${step.task_completed ?? 0}/${plural(total, "task")} completed`,
    ...others.flatMap(([count, word]) => (count ? [`${count} ${word}`] : [])),
  ].join(" · ");
}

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

/** What a filter asks of each qubit, without the step it reads: "t1 ≥ 20". */
export function conditionText({ kind, metric, threshold }: StepCondition): string {
  return kind === "metric" ? `${metric ?? "metric"} ≥ ${threshold ?? "?"}` : "succeeded";
}

/** The step, and the call when one is named, whose results a filter reads: "coherence.CheckT1". */
export function conditionSourceText(
  { source_key, source_call_id }: StepCondition,
  segment: WorkflowOverviewSegment,
): string {
  const source = withoutCall(source_key, segment);
  return source_call_id ? `${source}.${source_call_id}` : source;
}

/**
 * Why a segment's planned task runs were skipped, or null when none was. One a filter left out is
 * no failure, so the two are told apart: "4 left out by a filter · 2 after a failure".
 */
export function skippedRunsText({ skipped_runs }: WorkflowOverviewSegment): string | null {
  if (!skipped_runs) return null;
  const { excluded, after_failure } = skipped_runs;
  return (
    [
      excluded > 0 && `${excluded} left out by a filter`,
      after_failure > 0 && `${after_failure} after a failure`,
    ]
      .filter(Boolean)
      .join(" · ") || null
  );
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
