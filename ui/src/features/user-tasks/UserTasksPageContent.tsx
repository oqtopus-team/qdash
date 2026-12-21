import { useState } from "react";

import type { UserTaskSummary } from "@/schemas";

import { useListUserTasks } from "@/client/user-task/user-task";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { useProject } from "@/contexts/ProjectContext";
import { getApiErrorMessage } from "@/lib/utils/apiError";

import { UserTaskDetail } from "./UserTaskDetail";

interface TaskKey {
  backend: string;
  taskName: string;
}

const sameTask = (task: UserTaskSummary, key: TaskKey | null) =>
  key !== null && task.backend === key.backend && task.task_name === key.taskName;

/** The calibration tasks the current project registered, with their source and status. */
export function UserTasksPageContent() {
  const { canEdit } = useProject();
  const { data, isLoading, error } = useListUserTasks();
  const [selection, setSelection] = useState<TaskKey | null>(null);
  const tasks = data?.data.tasks ?? [];
  // The chosen task, or the first one until a task is chosen or after it is deleted.
  const selected = tasks.find((task) => sameTask(task, selection)) ?? tasks[0] ?? null;
  const selectedKey = selected ? toKey(selected) : null;

  return (
    <PageContainer maxWidth>
      <PageHeader
        title="Project Tasks"
        description="Calibration tasks registered for this project. Enabled tasks appear in the Tasks catalog and run like installed tasks."
      />
      {isLoading ? (
        <div className="flex justify-center p-8" role="status" aria-label="Loading tasks">
          <span className="loading loading-spinner loading-md" />
        </div>
      ) : error ? (
        <div className="alert alert-error">
          {getApiErrorMessage(error, "Failed to load project tasks")}
        </div>
      ) : tasks.length === 0 ? (
        <EmptyState
          title="No project tasks yet"
          description="Register a task with the createUserTask API, the QDash SDK, or an agent. Its source is checked before it is saved."
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-[minmax(16rem,22rem)_1fr]">
          <nav aria-label="Project tasks" className="card card-border bg-base-100">
            <ul className="menu w-full">
              {tasks.map((task) => (
                <li key={`${task.backend}/${task.task_name}`}>
                  <button
                    type="button"
                    className={sameTask(task, selectedKey) ? "menu-active" : ""}
                    aria-current={sameTask(task, selectedKey) ? "true" : undefined}
                    onClick={() => setSelection(toKey(task))}
                  >
                    <span className="min-w-0 flex-1 truncate">{task.task_name}</span>
                    <span className="badge badge-ghost badge-xs">{task.backend}</span>
                    <span
                      className={`badge badge-xs ${task.enabled ? "badge-success" : "badge-ghost"}`}
                    >
                      {task.enabled ? "Enabled" : "Disabled"}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>
          <div className="card card-border min-w-0 bg-base-100">
            {selected && (
              <UserTaskDetail
                key={`${selected.backend}/${selected.task_name}`}
                backend={selected.backend}
                taskName={selected.task_name}
                canEdit={canEdit}
                onDeleted={() => setSelection(null)}
              />
            )}
          </div>
        </div>
      )}
    </PageContainer>
  );
}

function toKey(task: UserTaskSummary): TaskKey {
  return { backend: task.backend, taskName: task.task_name };
}
