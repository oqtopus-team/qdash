import type { WorkflowOverviewSegment, WorkflowOverviewStep, WorkflowRunOverview } from "@/schemas";

import { AppLink } from "@/components/ui/AppLink";
import { PlannedStatusBadge } from "@/features/execution/PlannedStatusBadge";
import {
  backendChangeText,
  barrierReasonLabel,
  callLabel,
  conditionSourceText,
  conditionText,
  boundaryText,
  isBarrier,
  segmentStatus,
  segmentTitle,
  skippedRunsText,
  stepCallsText,
  stepTasksText,
  targetPlanDetail,
  targetPlanText,
} from "@/features/execution/workflowOverview";
import { WorkflowStepIcon } from "@/features/execution/WorkflowStepIcon";
import { filterResultText } from "@/lib/filterResult";

/** A `Barrier()` among the steps of a segment: a line across them that every target reaches. */
function BarrierRow({ step }: { step: WorkflowOverviewStep }) {
  return (
    <li className="py-1.5 text-xs">
      <div className="divider my-0 h-auto">
        <span className="flex max-w-full shrink-0 flex-wrap items-center justify-center gap-x-2 gap-y-1">
          <WorkflowStepIcon kind="explicit" className="text-base-content/60" />
          <span className="font-medium">
            <span className="mr-1 font-mono text-base-content/60">{step.index}.</span>
            {step.name}
          </span>
          <span className="text-base-content/60">Every target waits here</span>
          <PlannedStatusBadge status={step.status} size="badge-xs" />
        </span>
      </div>
    </li>
  );
}

/** A filter: what it asks of each qubit and, once its segment ended, whom it left out and why. */
function FilterRow({
  step,
  segment,
}: {
  step: WorkflowOverviewStep;
  segment: WorkflowOverviewSegment;
}) {
  const { condition, filter_result: result } = step;
  const excluded = result?.excluded ?? [];
  const more = (result?.excluded_count ?? 0) - excluded.length;
  return (
    <li className="flex flex-col gap-1 py-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <WorkflowStepIcon kind="filter" className="text-info" />
        <span className="min-w-0 truncate font-medium">
          <span className="mr-1 font-mono text-base-content/60">{step.index}.</span>
          {step.name}
        </span>
        {condition && (
          <span className="min-w-0 truncate text-base-content/60">
            <span className="font-mono">{conditionText(condition)}</span>, reads{" "}
            <span className="font-mono">{conditionSourceText(condition, segment)}</span>
          </span>
        )}
        <span className="ml-auto flex items-center gap-2">
          {result && (
            <span className="tabular-nums text-base-content/60">{filterResultText(result)}</span>
          )}
          <PlannedStatusBadge status={step.status} size="badge-xs" />
        </span>
      </div>
      {excluded.length > 0 && (
        <details className="pl-6">
          <summary className="w-fit cursor-pointer text-base-content/60 hover:text-base-content">
            Why {result?.excluded_count} {result?.excluded_count === 1 ? "was" : "were"} excluded
          </summary>
          <ul className="mt-1 flex flex-col gap-0.5" aria-label={`Excluded by ${step.name}`}>
            {excluded.map(({ target, reason }) => (
              <li key={target} className="wrap-anywhere">
                <span className="font-mono">Q{target}</span>: {reason}
              </li>
            ))}
            {more > 0 && <li className="text-base-content/60">{more} more in the execution</li>}
          </ul>
        </details>
      )}
    </li>
  );
}

function StepRow({ step }: { step: WorkflowOverviewStep }) {
  const plan = step.target_plan;
  const tasks = stepTasksText(step);
  return (
    <li className="flex flex-wrap items-center gap-x-2.5 gap-y-1 py-1.5 text-xs">
      <span className="min-w-0 truncate font-medium">
        <span className="mr-1 font-mono text-base-content/45">{step.index}.</span>
        {step.name}
      </span>
      <span className="min-w-0 truncate text-base-content/55" title={stepCallsText(step)}>
        {stepCallsText(step)}
      </span>
      {plan && (
        <span className="tabular-nums text-base-content/50" title={targetPlanDetail(plan)}>
          {targetPlanText(plan)}
        </span>
      )}
      <span className="ml-auto flex items-center gap-2">
        {tasks && (
          <span className="font-mono text-[11px] tabular-nums text-base-content/55">{tasks}</span>
        )}
        <PlannedStatusBadge status={step.status} size="badge-xs" />
      </span>
    </li>
  );
}

function SegmentItem({
  segment,
  executionHref,
}: {
  segment: WorkflowOverviewSegment;
  executionHref: (executionId: string) => string;
}) {
  const barrier = isBarrier(segment);
  const [step] = segment.steps;
  const tasks = barrier && step ? stepTasksText(step) : null;
  const skipped = skippedRunsText(segment);
  const backendChange = backendChangeText(segment);
  const boundary = boundaryText(segment);
  return (
    <li
      data-testid={barrier ? "workflow-barrier" : "workflow-segment"}
      className={`overflow-hidden ${
        barrier
          ? "flex flex-col gap-2 border-y-4 border-double border-base-content/30 bg-base-200/60 px-3 py-2"
          : `rounded-box border border-base-300/70 bg-base-200/15 ${
              boundary ? "border-t-4 border-double border-t-base-content/30" : ""
            }`
      }`}
    >
      <div
        className={`flex flex-wrap items-center gap-2 text-sm ${
          barrier ? "" : "border-b border-base-300/50 bg-base-200/35 px-3.5 py-2"
        }`}
      >
        <WorkflowStepIcon kind={segment.barrier_reason} className="text-base-content/55" />
        <span className="min-w-0 truncate font-medium">
          {barrier && `${step?.index}. `}
          {segmentTitle(segment)}
        </span>
        {barrier && (
          <span className="badge badge-outline badge-xs" title="Every target waits here">
            {barrierReasonLabel(segment)} barrier
          </span>
        )}
        {boundary && (
          <span className="badge badge-outline badge-xs gap-1" title={boundary.wait}>
            <WorkflowStepIcon kind={boundary.kind} className="h-3 w-3" />
            {boundary.label} boundary
          </span>
        )}
        {segment.scheduling_policy && (
          <span className="badge badge-ghost badge-xs" title="Orders the steps' ready work">
            Policy: <span className="font-mono">{segment.scheduling_policy}</span>
          </span>
        )}
        {skipped && (
          <span className="text-xs tabular-nums text-base-content/60">
            Skipped task runs: {skipped}
          </span>
        )}
        {backendChange && (
          <span className="badge badge-soft badge-sm">
            <span className="sr-only">Backend: </span>
            {backendChange}
          </span>
        )}
        {tasks && <span className="text-xs tabular-nums text-base-content/60">{tasks}</span>}
        <span className="ml-auto flex shrink-0 items-center gap-2">
          {segment.execution_id && (
            <AppLink
              href={executionHref(segment.execution_id)}
              className="link link-hover font-mono text-xs text-primary"
            >
              {segment.execution_id}
            </AppLink>
          )}
          <PlannedStatusBadge status={segmentStatus(segment)} />
        </span>
      </div>
      {barrier ? (
        step?.target_plan && (
          <p
            className="text-xs tabular-nums text-base-content/60"
            title={targetPlanDetail(step.target_plan)}
          >
            {targetPlanText(step.target_plan)}
          </p>
        )
      ) : (
        <ol
          className="flex flex-col divide-y divide-base-300/40 px-3.5 py-1"
          aria-label={`Steps of ${segmentTitle(segment)}`}
        >
          {segment.steps.map((entry) =>
            entry.kind === "filter" ? (
              <FilterRow key={entry.key} step={entry} segment={segment} />
            ) : entry.kind === "barrier" ? (
              <BarrierRow key={entry.key} step={entry} />
            ) : (
              <StepRow key={entry.key} step={entry} />
            ),
          )}
        </ol>
      )}
    </li>
  );
}

/** The segments of each `session.run()` call, in order; one group when the run made only one. */
function segmentsByCall(segments: readonly WorkflowOverviewSegment[]) {
  const calls = new Map<string | null, WorkflowOverviewSegment[]>();
  for (const segment of segments) {
    const label = callLabel(segment);
    calls.set(label, [...(calls.get(label) ?? []), segment]);
  }
  return [...calls];
}

/**
 * The planned workflow of one run, from the spec it ran: its segments, whose targets go through the
 * steps on their own, and the barriers at which every target waits. What has not started is listed
 * too, marked as such. A Python flow that ran several specs lists each call apart.
 */
export function CalibrationRunOverview({
  overview,
  executionHref,
}: {
  overview: WorkflowRunOverview;
  executionHref: (executionId: string) => string;
}) {
  return (
    <div className="flex flex-col gap-4">
      {segmentsByCall(overview.segments).map(([call, segments]) => (
        <div key={call} className="flex flex-col gap-2">
          {call && <p className="text-xs font-medium text-base-content/60">{call}</p>}
          <ol
            className="flex flex-col gap-2"
            aria-label={call ? `Workflow, ${call.toLowerCase()}` : "Workflow"}
          >
            {segments.map((segment) => (
              <SegmentItem
                key={segment.segment_id}
                segment={segment}
                executionHref={executionHref}
              />
            ))}
          </ol>
        </div>
      ))}
    </div>
  );
}
