import { AlertCircle, ArrowUpRight, MessageSquareText } from "lucide-react";

import { AppLink } from "@/components/ui/AppLink";
import { QubitTile } from "@/components/ui/QubitTile";
import { TaskWarningsBadge } from "@/components/ui/TaskWarnings";
import { compactId, statusBadgeClass } from "@/features/task-results/TaskResultPreviewSidebar";
import { formatDateTime } from "@/lib/utils/datetime";
import type { TaskResultListItem } from "@/schemas";

function isFailureStatus(status: string): boolean {
  return status === "failed";
}

export function TaskResultsClassicRow({
  item,
  isSelected,
  onSelect,
}: {
  item: TaskResultListItem;
  isSelected: boolean;
  onSelect: () => void;
}) {
  const message = item.message?.trim();
  const isFailure = isFailureStatus(item.status);

  return (
    <tr
      role="button"
      tabIndex={0}
      aria-label={`Preview ${item.task_name || "unnamed"} task result for ${item.qid || "unknown target"}`}
      aria-current={isSelected ? "true" : undefined}
      className={`cursor-pointer align-top focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary ${isSelected ? "bg-primary/10" : ""}`}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget) return;
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelect();
        }
      }}
    >
      <td className="whitespace-nowrap">
        <div className="flex items-center gap-1">
          <span className={`badge badge-sm ${statusBadgeClass(item.status)}`}>{item.status}</span>
          <TaskWarningsBadge warnings={item.warnings} />
        </div>
      </td>
      <td className="min-w-40 max-w-64">
        <AppLink
          href={`/task-results/${item.task_id}`}
          className="inline-flex max-w-full items-center gap-1 font-medium text-primary hover:underline"
          onClick={(event) => event.stopPropagation()}
        >
          <span className="truncate">{item.task_name || "Unnamed"}</span>
          <ArrowUpRight className="h-3 w-3 shrink-0" aria-hidden="true" />
        </AppLink>
        <div className="mt-0.5 font-mono text-xs text-base-content/60">
          {compactId(item.task_id)}
        </div>
      </td>
      <td className="whitespace-nowrap">
        {item.qid ? (
          <QubitTile qid={item.qid} />
        ) : (
          <span className="text-xs text-base-content/60">-</span>
        )}
        <div className="mt-0.5 font-mono text-xs text-base-content/60">{item.chip_id || "-"}</div>
      </td>
      <td className="whitespace-nowrap">
        <AppLink
          href={`/execution/${encodeURIComponent(item.chip_id)}/${encodeURIComponent(item.execution_id)}`}
          className="font-mono text-xs text-primary hover:underline"
          onClick={(event) => event.stopPropagation()}
        >
          {compactId(item.execution_id)}
        </AppLink>
        <div className="mt-0.5 text-xs text-base-content/60">{item.username || "-"}</div>
      </td>
      <td className="whitespace-nowrap">
        <div className="font-mono text-xs">{formatDateTime(item.start_at)}</div>
        <div className="mt-0.5 font-mono text-xs text-base-content/60">
          {item.elapsed_time || "-"}
        </div>
      </td>
      <td className="min-w-64">
        {message ? (
          <div className="flex gap-2">
            {isFailure ? (
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-error" aria-hidden="true" />
            ) : (
              <MessageSquareText
                className="mt-0.5 h-3.5 w-3.5 shrink-0 text-base-content/40"
                aria-hidden="true"
              />
            )}
            <div className="min-w-0">
              <div className="line-clamp-2 text-xs text-base-content/70 break-words">{message}</div>
              {item.has_stack_trace && (
                <span className="badge badge-xs badge-outline mt-1">Stack trace</span>
              )}
            </div>
          </div>
        ) : (
          <span className="text-xs text-base-content/40">No message</span>
        )}
      </td>
    </tr>
  );
}
