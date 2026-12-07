"use client";

import { TriangleAlert } from "lucide-react";
import { twMerge } from "tailwind-merge";

import type { TaskWarning } from "@/schemas";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";

type Warnings = readonly TaskWarning[] | null | undefined;

/** "1 quality warning" / "3 quality warnings". */
export function taskWarningsLabel(count: number): string {
  return `${count} quality warning${count === 1 ? "" : "s"}`;
}

/**
 * Compact warning count for a task row, card, or node. A clean task renders nothing, so
 * the indicator only appears on results that deserve a closer look; hovering lists them.
 */
export function TaskWarningsBadge({
  warnings,
  className,
}: {
  warnings: Warnings;
  className?: string;
}) {
  if (!warnings?.length) return null;
  const label = taskWarningsLabel(warnings.length);

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          role="img"
          aria-label={label}
          data-testid="task-warnings-badge"
          className={twMerge("badge badge-warning badge-xs shrink-0 gap-0.5 px-1", className)}
        >
          <TriangleAlert aria-hidden="true" className="h-2.5 w-2.5" strokeWidth={2.5} />
          {warnings.length}
        </span>
      </TooltipTrigger>
      <TooltipContent>
        <ul className="space-y-1">
          {warnings.map((warning, index) => (
            <li key={`${warning.code}-${index}`}>
              <span className="font-mono font-medium">{warning.code}</span>
              <span className="text-base-content/70"> — {warning.message}</span>
            </li>
          ))}
        </ul>
      </TooltipContent>
    </Tooltip>
  );
}

/**
 * Full warning list for a task detail view: why a completed task was flagged. Renders
 * nothing for a clean task.
 */
export function TaskWarningsPanel({
  warnings,
  className,
}: {
  warnings: Warnings;
  className?: string;
}) {
  if (!warnings?.length) return null;

  return (
    <section
      aria-label="Quality warnings"
      className={twMerge("min-w-0 overflow-hidden rounded-lg border border-warning/40", className)}
    >
      <div className="flex items-center gap-2 bg-warning/10 px-3 py-2 text-sm font-medium text-base-content">
        <TriangleAlert aria-hidden="true" className="h-3.5 w-3.5 shrink-0 text-warning" />
        <span className="min-w-0 flex-1">Quality warnings</span>
        <span className="badge badge-warning badge-sm">{warnings.length}</span>
      </div>
      <ul className="divide-y divide-base-300 bg-warning/5">
        {warnings.map((warning, index) => (
          <li
            key={`${warning.code}-${index}`}
            className="flex min-w-0 flex-col gap-0.5 px-3 py-2 sm:flex-row sm:items-baseline sm:gap-3"
          >
            <code className="shrink-0 font-mono text-xs font-medium text-base-content">
              {warning.code}
            </code>
            <span className="min-w-0 break-words text-xs text-base-content/70">
              {warning.message}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
