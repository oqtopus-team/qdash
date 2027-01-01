import { Layers, Milestone } from "lucide-react";

import type { WorkflowOverviewSegment, WorkflowOverviewStep, WorkflowRunOverview } from "@/schemas";

import { AppLink } from "@/components/ui/AppLink";
import { PlannedStatusBadge } from "@/features/execution/PlannedStatusBadge";
import {
  backendChangeText,
  barrierReasonLabel,
  callLabel,
  filterDeltaText,
  isBarrier,
  segmentStatus,
  segmentTitle,
  stepCallsText,
  stepTasksText,
  targetPlanDetail,
  targetPlanText,
} from "@/features/execution/workflowOverview";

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
  const Icon = barrier ? Milestone : Layers;
  const [step] = segment.steps;
  const tasks = barrier && step ? stepTasksText(step) : null;
  const delta = filterDeltaText(segment);
  const backendChange = backendChangeText(segment);
  return (
    <li
      data-testid={barrier ? "workflow-barrier" : "workflow-segment"}
      className={`overflow-hidden ${
        barrier
          ? "flex flex-col gap-2 border-y-4 border-double border-base-content/30 bg-base-200/60 px-3 py-2"
          : "rounded-box border border-base-300/70 bg-base-200/15"
      }`}
    >
      <div
        className={`flex flex-wrap items-center gap-2 text-sm ${
          barrier ? "" : "border-b border-base-300/50 bg-base-200/35 px-3.5 py-2"
        }`}
      >
        <Icon className="h-4 w-4 shrink-0 text-base-content/55" aria-hidden="true" />
        <span className="min-w-0 truncate font-medium">
          {barrier && `${step?.index}. `}
          {segmentTitle(segment)}
        </span>
        {barrier && (
          <span className="badge badge-outline badge-xs" title="Every target waits here">
            {barrierReasonLabel(segment)} barrier
          </span>
        )}
        {delta && (
          <span
            className="badge badge-soft badge-sm tabular-nums"
            title={segment.filter_delta?.summary}
          >
            <span className="sr-only">Candidates: </span>
            {delta}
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
          {segment.steps.map((entry) => (
            <StepRow key={entry.key} step={entry} />
          ))}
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
