import { Layers, Milestone } from "lucide-react";

import type { WorkflowOverviewSegment, WorkflowOverviewStep, WorkflowRunOverview } from "@/schemas";

import { AppLink } from "@/components/ui/AppLink";
import { PlannedStatusBadge } from "@/features/execution/PlannedStatusBadge";
import {
  backendChangeText,
  barrierReasonLabel,
  filterDeltaText,
  isBarrier,
  segmentTitle,
  stepCallsText,
  targetPlanDetail,
  targetPlanText,
} from "@/features/execution/workflowOverview";

function StepRow({ step }: { step: WorkflowOverviewStep }) {
  const plan = step.target_plan;
  return (
    <li className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
      <span className="min-w-0 truncate font-medium">
        {step.index}. {step.name}
      </span>
      <span className="min-w-0 truncate text-base-content/60" title={stepCallsText(step)}>
        {stepCallsText(step)}
      </span>
      {plan && (
        <span className="tabular-nums text-base-content/60" title={targetPlanDetail(plan)}>
          {targetPlanText(plan)}
        </span>
      )}
      <span className="ml-auto">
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
  const delta = filterDeltaText(segment);
  const backendChange = backendChangeText(segment);
  return (
    <li
      data-testid={barrier ? "workflow-barrier" : "workflow-segment"}
      className={`flex flex-col gap-2 px-3 py-2 ${
        barrier
          ? "border-y-4 border-double border-base-content/30 bg-base-200/60"
          : "rounded-box border border-base-300"
      }`}
    >
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Icon className="h-4 w-4 shrink-0 text-base-content/60" aria-hidden="true" />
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
        <span className="ml-auto flex shrink-0 items-center gap-2">
          {segment.execution_id && (
            <AppLink
              href={executionHref(segment.execution_id)}
              className="link link-hover font-mono text-xs"
            >
              {segment.execution_id}
            </AppLink>
          )}
          <PlannedStatusBadge status={segment.status} />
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
        <ol className="flex flex-col gap-1" aria-label={`Steps of ${segmentTitle(segment)}`}>
          {segment.steps.map((entry) => (
            <StepRow key={entry.key} step={entry} />
          ))}
        </ol>
      )}
    </li>
  );
}

/**
 * The planned workflow of one run, from the spec it was launched with: its segments, whose targets
 * go through the steps on their own, and the barriers at which every target waits. What has not
 * started is listed too, marked as such.
 */
export function CalibrationRunOverview({
  overview,
  executionHref,
}: {
  overview: WorkflowRunOverview;
  executionHref: (executionId: string) => string;
}) {
  return (
    <ol className="flex flex-col gap-2" aria-label="Workflow">
      {overview.segments.map((segment) => (
        <SegmentItem key={segment.segment_id} segment={segment} executionHref={executionHref} />
      ))}
    </ol>
  );
}
