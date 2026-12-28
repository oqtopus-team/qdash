import { AlertCircle, ArrowUpRight } from "lucide-react";
import { memo } from "react";

import { AppLink } from "@/components/ui/AppLink";
import { QubitTile } from "@/components/ui/QubitTile";
import { TaskWarningsBadge } from "@/components/ui/TaskWarnings";
import {
  type FigureStripHandlers,
  FigureThumbnailStrip,
} from "@/features/task-results/browse/FigureThumbnailStrip";
import { compactId, statusBadgeClass } from "@/features/task-results/TaskResultPreviewSidebar";
import { formatDateTime } from "@/lib/utils/datetime";
import type { TaskResultListItem } from "@/schemas";

interface BrowseTableRowProps extends FigureStripHandlers {
  item: TaskResultListItem;
  scopeKey: string;
  ariaRowIndex: number;
  isSelected: boolean;
  /** The keyboard cursor is on this row. */
  isActive: boolean;
}

/**
 * One result in a row of fixed height. A click anywhere opens the preview sidebar; the task name
 * is the button that does so from the keyboard.
 */
export const BrowseTableRow = memo(function BrowseTableRow({
  item,
  scopeKey,
  ariaRowIndex,
  isSelected,
  isActive,
  ...figureHandlers
}: BrowseTableRowProps) {
  const taskName = item.task_name || "Unnamed";
  const message = item.message?.trim();
  const target = item.qid || "unknown target";

  return (
    <tr
      aria-rowindex={ariaRowIndex}
      aria-current={isSelected ? "true" : undefined}
      data-task-id={item.task_id}
      data-active={isActive ? "true" : undefined}
      className={`h-14 cursor-pointer hover:bg-base-200/80 [&>td]:h-14 [&>td]:overflow-hidden [&>td]:py-0 ${isSelected ? "bg-primary/10" : isActive ? "bg-base-200/60" : ""} ${isActive ? "ring-1 ring-inset ring-primary/50" : ""}`}
      onClick={() => figureHandlers.onOpen(item.task_id)}
    >
      <td>
        <div className="flex items-center gap-1">
          <span className={`badge badge-sm ${statusBadgeClass(item.status)}`}>{item.status}</span>
          <TaskWarningsBadge warnings={item.warnings} />
        </div>
      </td>
      <td>
        <div className="flex min-w-0 items-center gap-1">
          <button
            type="button"
            className="min-w-0 cursor-pointer truncate text-left font-medium text-primary hover:underline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
            aria-label={`Preview ${taskName} task result for ${target}`}
            title={taskName}
            onClick={(event) => {
              event.stopPropagation();
              figureHandlers.onOpen(item.task_id);
            }}
          >
            {taskName}
          </button>
          <AppLink
            href={`/task-results/${item.task_id}`}
            className="shrink-0 rounded p-0.5 text-primary hover:bg-base-300"
            aria-label={`Open full page of ${taskName} for ${target}`}
            title="Open full page"
            // Pointing at a row must not load the full result.
            preload={false}
            onClick={(event) => event.stopPropagation()}
          >
            <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
          </AppLink>
        </div>
        <div className="truncate font-mono text-xs text-base-content/60">
          {compactId(item.task_id)}
        </div>
      </td>
      <td>
        {item.qid ? (
          <QubitTile qid={item.qid} />
        ) : (
          <span className="text-xs text-base-content/60">-</span>
        )}
        <div className="truncate font-mono text-xs text-base-content/60">{item.chip_id || "-"}</div>
      </td>
      <td>
        <AppLink
          href={`/execution/${encodeURIComponent(item.chip_id)}/${encodeURIComponent(item.execution_id)}`}
          className="font-mono text-xs text-primary hover:underline"
          onClick={(event) => event.stopPropagation()}
        >
          {compactId(item.execution_id)}
        </AppLink>
        <div className="truncate text-xs text-base-content/60">{item.username || "-"}</div>
      </td>
      <td className="whitespace-nowrap font-mono text-xs">
        <div>{formatDateTime(item.start_at)}</div>
        <div className="text-base-content/60">{item.elapsed_time || "-"}</div>
      </td>
      <td>
        <FigureThumbnailStrip item={item} scopeKey={scopeKey} {...figureHandlers} />
      </td>
      <td>
        <div className="flex min-w-0 items-center gap-2 text-xs text-base-content/70">
          {message ? (
            <>
              {item.status === "failed" && (
                <AlertCircle className="h-3.5 w-3.5 shrink-0 text-error" aria-hidden="true" />
              )}
              <span className="min-w-0 truncate" title={message}>
                {message}
              </span>
            </>
          ) : (
            <span className="text-base-content/60">No message</span>
          )}
          {item.has_stack_trace && (
            <span className="badge badge-xs badge-outline shrink-0">Stack trace</span>
          )}
        </div>
      </td>
    </tr>
  );
});
