import type { ReactNode } from "react";

import { History, Keyboard, X } from "lucide-react";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { formatDateTime } from "@/lib/utils/datetime";
import type { Task } from "@/schemas";

const STATUS_BADGE: Record<string, string> = {
  completed: "badge-success",
  failed: "badge-error",
  running: "badge-warning",
};

/** First entry of a figure path list (or the single path), or null without one. */
function firstPath(path: string | string[] | null | undefined): string | null {
  if (!path) return null;
  return Array.isArray(path) ? (path[0] ?? null) : path;
}

interface TaskInspectorPanelProps {
  /** Accessible name of the panel, such as "Qubit 12 inspector". */
  label: string;
  /** Heading badge text, such as "Q12" or "0 → 1". */
  badge: string;
  /** ID the figure belongs to, passed to `TaskFigure`. */
  figureId: string;
  taskName: string;
  task: Task | null;
  /** Unit of the arrow-key hint, such as "qubits". */
  stepNoun: string;
  onOpenHistory: () => void;
  onClose: () => void;
  /** Extra actions after History, such as a Details link. */
  actions?: ReactNode;
}

/**
 * Side panel for the item selected on a chip task canvas: status, last update, and the live
 * result figure. It stays open while the arrow keys step the selection, so figures of
 * neighboring qubits or couplings can be compared without reopening a dialog.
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
  const figurePath = firstPath(task?.figure_path);
  // The interactive figure at the same index as the image shown.
  const jsonFigurePath = firstPath(task?.json_figure_path);
  const status = task?.status ?? null;

  return (
    <aside
      aria-label={label}
      className="flex flex-col gap-4 rounded-box border border-base-300 bg-base-100 p-4"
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

      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <dt className="text-base-content/60">Task</dt>
        <dd className="truncate font-medium">{taskName}</dd>
        <dt className="text-base-content/60">Updated</dt>
        <dd className="tabular-nums" data-testid="inspector-updated">
          {task ? formatDateTime(task.end_at ?? task.start_at ?? null) : "No result"}
        </dd>
      </dl>

      {figurePath ? (
        <div className="h-56 overflow-hidden rounded-field border border-base-300 bg-base-100">
          <TaskFigure
            path={figurePath}
            jsonFigurePath={jsonFigurePath}
            qid={figureId}
            className="h-full w-full"
            fit
          />
        </div>
      ) : (
        <p className="rounded-field border border-dashed border-base-300 px-3 py-6 text-center text-xs text-base-content/60">
          {task ? "No figure for this result" : "No result for this task"}
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-sm" onClick={onOpenHistory}>
          <History data-icon="inline-start" aria-hidden="true" />
          History
        </button>
        {actions}
      </div>

      <p className="flex items-center gap-1.5 text-xs text-base-content/60">
        <Keyboard className="size-3.5 shrink-0" aria-hidden="true" />
        Arrow keys to step between {stepNoun}
      </p>
    </aside>
  );
}
