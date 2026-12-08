"use client";

import { BookOpen, ImageIcon } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { statusBadgeClass } from "@/components/features/task-results/TaskResultPreviewSidebar";
import { QubitTile } from "@/components/ui/QubitTile";
import type { ExecutionTriageEvidenceTask } from "@/schemas";

import { knowledgeHref, taskResultHref } from "./executionTriageDisplay";

/** "comfortable" gives each figure room on the report page; "compact" fits the panels. */
type EvidenceSize = "compact" | "comfortable";

const FIGURE_BOX: Record<EvidenceSize, string> = {
  compact: "h-36",
  comfortable: "h-64",
};

const GRID: Record<EvidenceSize, string> = {
  compact: "grid-cols-1 sm:grid-cols-2 xl:grid-cols-3",
  comfortable: "grid-cols-1 md:grid-cols-2",
};

function EvidenceCard({
  task,
  size,
  onSelectTask,
}: {
  task: ExecutionTriageEvidenceTask;
  size: EvidenceSize;
  onSelectTask?: (taskId: string) => void;
}) {
  const figures = task.figure_path ?? [];
  return (
    <li className="flex min-w-0 flex-col gap-2 rounded-lg border border-base-300 bg-base-100 p-2">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-xs">
        <span className="truncate font-medium" title={task.task_name}>
          {task.task_name}
        </span>
        {task.qid ? <QubitTile qid={task.qid} /> : null}
        <span className={`badge badge-soft badge-xs ${statusBadgeClass(task.status)}`}>
          {task.status}
        </span>
        <AppLink
          href={knowledgeHref(task.task_name)}
          className="link link-hover ml-auto inline-flex shrink-0 items-center gap-1 text-base-content/60"
          aria-label={`task.md of ${task.task_name}`}
          title={`Open the task knowledge (task.md) of ${task.task_name}`}
        >
          <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
          task.md
        </AppLink>
      </div>
      {onSelectTask ? (
        <button
          type="button"
          className="link link-hover self-start truncate font-mono text-xs text-base-content/70"
          onClick={() => onSelectTask(task.task_id)}
          title={`Open task ${task.task_id}`}
        >
          {task.task_id}
        </button>
      ) : (
        <AppLink
          href={taskResultHref(task.task_id)}
          className="link link-hover self-start truncate font-mono text-xs text-base-content/70"
          title={`Open task result ${task.task_id}`}
        >
          {task.task_id}
        </AppLink>
      )}
      {figures.length > 0 ? (
        <div className={`${FIGURE_BOX[size]} overflow-hidden rounded bg-base-200`}>
          <TaskFigure path={figures} qid={task.qid} fit />
        </div>
      ) : (
        <div
          className={`${FIGURE_BOX[size]} flex items-center justify-center gap-1 rounded bg-base-200 text-xs text-base-content/50`}
        >
          <ImageIcon className="h-4 w-4" aria-hidden="true" />
          No figure
        </div>
      )}
    </li>
  );
}

/**
 * The task results a diagnosis cites, then the ones it flagged, each with its figures and a link
 * to its task's knowledge (task.md). With `onSelectTask` a task ID opens that result in place;
 * without it the ID links to the result's own page.
 */
export function DiagnosisEvidence({
  tasks,
  size = "compact",
  onSelectTask,
}: {
  tasks: ExecutionTriageEvidenceTask[] | undefined;
  size?: EvidenceSize;
  onSelectTask?: (taskId: string) => void;
}) {
  if (!tasks?.length) return null;
  return (
    <ul className={`grid gap-2 ${GRID[size]}`} aria-label="Cited tasks and figures">
      {tasks.map((task) => (
        <EvidenceCard key={task.task_id} task={task} size={size} onSelectTask={onSelectTask} />
      ))}
    </ul>
  );
}
