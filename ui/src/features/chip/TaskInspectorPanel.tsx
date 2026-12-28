import type { ReactNode } from "react";

import { History, Keyboard, X } from "lucide-react";

import { AppLink } from "@/components/ui/AppLink";
import { type ChipTaskRow, detailTaskId } from "@/lib/utils/chipTaskRow";

import { SummaryInspectorDetails } from "./SummaryInspectorDetails";
import { TaskInspectorDetails } from "./TaskInspectorDetails";

const STATUS_BADGE: Record<string, string> = {
  completed: "badge-success",
  failed: "badge-error",
  running: "badge-warning",
};

interface TaskInspectorPanelProps {
  /** Accessible name of the panel, such as "Qubit 12 inspector". */
  label: string;
  /** Heading badge text, such as "Q12" or "0 → 1". */
  badge: string;
  /** ID the figure belongs to, passed to `TaskFigure`. */
  figureId: string;
  taskName: string;
  task: ChipTaskRow | null;
  /** Unit of the arrow-key hint, such as "qubits". */
  stepNoun: string;
  onOpenHistory: () => void;
  onClose: () => void;
  /** Extra actions after History, such as a Details link. */
  actions?: ReactNode;
}

/**
 * Side panel for the item selected on a chip task canvas: status, then the details of its
 * result, loaded for the selected item alone when the canvas holds only a summary. It stays open while the arrow keys step the selection,
 * so neighboring qubits or couplings can be compared without reopening a dialog. On wide
 * screens it scrolls within the canvas height instead of stretching the page.
 */
export function TaskInspectorPanel({
  label,
  badge,
  figureId,
  taskName,
  task,
  stepNoun,
  onOpenHistory,
  onClose,
  actions,
}: TaskInspectorPanelProps) {
  const status = task?.status ?? null;
  const summaryTaskId = detailTaskId(task);

  return (
    <aside
      aria-label={label}
      // Block flow, not a flex column: a capped flex column would shrink its overflow-hidden
      // sections, such as the warnings, to slivers instead of scrolling.
      className="min-w-0 space-y-4 rounded-box border border-base-300 bg-base-100 p-4 lg:max-h-[min(70vh,720px)] lg:overflow-y-auto"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="badge badge-primary font-medium tabular-nums">{badge}</span>
          {status && (
            <span className={`badge badge-sm ${STATUS_BADGE[status] ?? "badge-ghost"}`}>
              {status}
            </span>
          )}
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-square"
          aria-label="Close inspector"
          onClick={onClose}
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>

      {task && summaryTaskId !== null ? (
        <SummaryInspectorDetails
          taskName={taskName}
          summary={task}
          taskId={summaryTaskId}
          figureId={figureId}
        />
      ) : (
        <TaskInspectorDetails taskName={taskName} task={task} figureId={figureId} />
      )}

      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-sm" onClick={onOpenHistory}>
          <History data-icon="inline-start" aria-hidden="true" />
          History
        </button>
        {actions}
        {task?.task_id && (
          <AppLink
            href={`/task-results/${encodeURIComponent(task.task_id)}`}
            className="btn btn-ghost btn-sm"
          >
            Result
          </AppLink>
        )}
      </div>

      <p className="flex items-center gap-1.5 text-xs text-base-content/60">
        <Keyboard className="size-3.5 shrink-0" aria-hidden="true" />
        Arrow keys to step between {stepNoun}
      </p>
    </aside>
  );
}
