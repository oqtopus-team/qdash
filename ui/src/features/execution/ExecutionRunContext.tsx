import { ChevronRight } from "lucide-react";

import type { WorkflowOverviewSegment, WorkflowRunOverview } from "@/schemas";

import { AppLink } from "@/components/ui/AppLink";

import { PlannedStatusBadge } from "./PlannedStatusBadge";
import {
  barrierReasonLabel,
  callLabel,
  boundaryText,
  isBarrier,
  segmentStatus,
  segmentTitle,
} from "./workflowOverview";
import { WorkflowStepIcon } from "./WorkflowStepIcon";

function SegmentLabel({ segment }: { segment: WorkflowOverviewSegment }) {
  const barrier = isBarrier(segment);
  return (
    <>
      <WorkflowStepIcon kind={segment.barrier_reason} />
      {barrier && <span className="sr-only">Barrier: </span>}
      <span className="max-w-48 truncate">{segmentTitle(segment)}</span>
      <PlannedStatusBadge status={segmentStatus(segment)} size="badge-xs" />
    </>
  );
}

const itemClass = (segment: WorkflowOverviewSegment, isCurrent: boolean) =>
  `flex items-center gap-1.5 rounded-field border px-2 py-1 text-xs ${
    isBarrier(segment) ? "border-double border-base-content/40 border-[3px]" : "border-base-300"
  } ${isCurrent ? "bg-primary/10 font-medium ring-2 ring-primary" : "bg-base-100"}`;

/**
 * Where an execution stands in the workflow of its run: every segment and barrier in order, the
 * one shown now marked, with links to the others that have started.
 */
export function ExecutionRunContext({
  overview,
  runLabel,
  executionId,
  executionHref,
}: {
  overview: WorkflowRunOverview;
  runLabel: string;
  /** The execution the page shows. */
  executionId: string;
  executionHref: (executionId: string) => string;
}) {
  const { segments } = overview;
  const position = segments.findIndex((segment) => segment.execution_id === executionId);
  return (
    <nav
      aria-label="Workflow of this run"
      className="flex flex-col gap-2 rounded-box border border-base-300 px-3 py-2 sm:flex-row sm:items-center"
    >
      <p className="shrink-0 text-xs text-base-content/60">
        {runLabel}
        {position >= 0 && (
          <span className="tabular-nums">
            {" "}
            · {position + 1} of {segments.length}
          </span>
        )}
      </p>
      <ol className="flex min-w-0 flex-wrap items-center gap-1">
        {segments.map((segment, index) => {
          const isCurrent = index === position;
          const call = callLabel(segment);
          const startsCall =
            call !== null && segments[index - 1]?.call_index !== segment.call_index;
          const boundary = boundaryText(segment);
          const title = isBarrier(segment)
            ? `${barrierReasonLabel(segment)} barrier: every target waits here`
            : segment.steps.map((step) => step.name).join(" → ");
          return (
            <li key={segment.segment_id} className="flex min-w-0 items-center gap-1">
              {startsCall && (
                <span className={`text-xs text-base-content/60 ${index > 0 ? "ml-3" : ""}`}>
                  {call}
                </span>
              )}
              {index > 0 && !startsCall && !boundary && (
                <ChevronRight
                  className="h-3.5 w-3.5 shrink-0 text-base-content/40"
                  aria-hidden="true"
                />
              )}
              {boundary && (
                <span
                  className="flex items-center gap-1 text-xs text-base-content/60"
                  title={boundary.wait}
                >
                  <WorkflowStepIcon kind={boundary.kind} />
                  {boundary.label}
                </span>
              )}
              {segment.execution_id && !isCurrent ? (
                <AppLink
                  href={executionHref(segment.execution_id)}
                  className={`${itemClass(segment, false)} hover:bg-base-200`}
                  title={title}
                >
                  <SegmentLabel segment={segment} />
                </AppLink>
              ) : (
                <span
                  className={itemClass(segment, isCurrent)}
                  aria-current={isCurrent ? "step" : undefined}
                  title={title}
                >
                  <SegmentLabel segment={segment} />
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
