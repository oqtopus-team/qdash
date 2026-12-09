"use client";

import { useGetTaskResult } from "@/client/task/task";
import { TaskFigure, type TaskFigureProps } from "@/components/charts/TaskFigure";

type TaskResultFigureProps = Omit<TaskFigureProps, "path" | "jsonFigurePath"> & {
  taskId: string;
};

/**
 * The figures of a task result loaded by its id, for views whose task record does not carry
 * the figure paths. `TaskFigure` renders them once the result arrives.
 */
export function TaskResultFigure({ taskId, ...figureProps }: TaskResultFigureProps) {
  const { data, isLoading, error } = useGetTaskResult(taskId);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full">
        <span className="loading loading-spinner loading-lg" aria-label="Loading figure" />
      </div>
    );
  }

  // Kept from the original TaskFigure: an error without a message falls through to the
  // no-figure state.
  const errorMessage = error instanceof Error ? error.message : null;
  if (errorMessage) {
    return (
      <div className="alert alert-error">
        <span>Error loading figure: {errorMessage}</span>
      </div>
    );
  }

  const taskResult = data?.data;
  return (
    <TaskFigure
      {...figureProps}
      path={taskResult?.figure_path}
      jsonFigurePath={taskResult?.json_figure_path}
    />
  );
}
