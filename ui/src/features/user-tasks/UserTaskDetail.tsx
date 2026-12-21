import { useState } from "react";

import { Trash2 } from "lucide-react";

import type { UserTaskResponse } from "@/schemas";

import { useGetUserTask } from "@/client/user-task/user-task";
import { CodeBlock } from "@/components/ui/CodeBlock";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { formatDateTime } from "@/lib/utils/datetime";

import { useUserTaskActions } from "./useUserTaskActions";

interface UserTaskDetailProps {
  backend: string;
  taskName: string;
  canEdit: boolean;
  onDeleted: () => void;
}

/** A project task's source, extracted parameters, revision, and management actions. */
export function UserTaskDetail({ backend, taskName, canEdit, onDeleted }: UserTaskDetailProps) {
  const { data, isLoading, error } = useGetUserTask(backend, taskName);
  const actions = useUserTaskActions();
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  if (isLoading) {
    return (
      <div className="flex justify-center p-8" role="status" aria-label="Loading task">
        <span className="loading loading-spinner loading-md" />
      </div>
    );
  }
  if (error || !data?.data) {
    return <div className="alert alert-error m-4">Unable to load {taskName}.</div>;
  }
  const task = data.data;

  return (
    <article className="flex flex-col gap-4 p-4" aria-labelledby="user-task-title">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="user-task-title" className="truncate text-lg font-medium">
            {task.task_name}
          </h2>
          <p className="text-sm text-base-content/60">{task.description || "No description"}</p>
          <div className="mt-2 flex flex-wrap gap-2 text-xs">
            <span className="badge badge-outline badge-sm">{task.backend}</span>
            {task.task_type && (
              <span className="badge badge-outline badge-sm">{task.task_type}</span>
            )}
            <span className="badge badge-ghost badge-sm">Revision {task.revision}</span>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <label className="choice-field gap-2 text-sm">
            <input
              type="checkbox"
              className="toggle toggle-success toggle-sm"
              checked={task.enabled}
              disabled={!canEdit || actions.isUpdating}
              onChange={(event) =>
                actions.setEnabled(task.backend, task.task_name, event.target.checked)
              }
            />
            Enabled
          </label>
          {canEdit && (
            <button
              type="button"
              className="btn btn-outline btn-error btn-sm"
              onClick={() => setConfirmingDelete(true)}
            >
              <Trash2 data-icon="inline-start" className="h-4 w-4" />
              Delete
            </button>
          )}
        </div>
      </header>

      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-base-content/60">Registered by</dt>
        <dd>
          {task.created_by} · {formatDateTime(task.created_at)}
        </dd>
        <dt className="text-base-content/60">Last changed by</dt>
        <dd>
          {task.updated_by} · {formatDateTime(task.updated_at)}
        </dd>
      </dl>

      <ParameterSection task={task} />

      <section aria-labelledby="user-task-source">
        <h3 id="user-task-source" className="mb-2 text-sm font-medium">
          Source
        </h3>
        <CodeBlock language="python" title={`${task.class_name} · revision ${task.revision}`}>
          {task.source}
        </CodeBlock>
      </section>

      <ConfirmDialog
        open={confirmingDelete}
        onOpenChange={setConfirmingDelete}
        title={`Delete ${task.task_name}?`}
        description="Runs of this project no longer load the task. Results it already produced are kept."
        confirmLabel="Delete"
        destructive
        pending={actions.isDeleting}
        onConfirm={() =>
          actions.remove(task.backend, task.task_name, () => {
            setConfirmingDelete(false);
            onDeleted();
          })
        }
      />
    </article>
  );
}

function ParameterSection({ task }: { task: UserTaskResponse }) {
  const groups = [
    { label: "Input parameters", names: Object.keys(task.input_parameters) },
    { label: "Run parameters", names: Object.keys(task.run_parameters) },
    { label: "Output parameters", names: task.output_parameters },
  ];
  return (
    <section aria-labelledby="user-task-parameters">
      <h3 id="user-task-parameters" className="mb-2 text-sm font-medium">
        Parameters
      </h3>
      <div className="grid gap-3 sm:grid-cols-3">
        {groups.map((group) => (
          <div key={group.label} className="rounded-box border border-base-300 p-3">
            <h4 className="mb-1 text-xs font-medium text-base-content/60">{group.label}</h4>
            {group.names.length === 0 ? (
              <p className="text-xs text-base-content/50">None</p>
            ) : (
              <ul className="space-y-0.5 font-mono text-xs">
                {group.names.map((name) => (
                  <li key={name}>{name}</li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
