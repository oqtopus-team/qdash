import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

/** The Tasks URL has no default values to leave out. */
export const TASKS_SEARCH_DEFAULTS = {} as const;

const searchText = z.string().optional().catch(undefined);

/**
 * The Tasks page's URL: the task result a run starts from (`sourceTaskId`), the catalog's
 * backend and task, the workbench's chip and target, and the execution it started with the chip
 * and target it ran on. Every field may be missing.
 */
export const tasksSearchSchema = z.object({
  sourceTaskId: searchText,
  backend: searchText,
  task: searchText,
  chip: searchText,
  target: searchText,
  execution: searchText,
  executionChip: searchText,
  executionTarget: searchText,
});

type TasksSearch = z.output<typeof tasksSearchSchema>;

/** The changes that forget the started execution, so the workbench shows its setup again. */
export const CLEARED_TASK_RUN = {
  execution: undefined,
  executionChip: undefined,
  executionTarget: undefined,
} as const satisfies Partial<TasksSearch>;

const tasksRoute = getRouteApi("/_auth/tasks");

/**
 * The Tasks page's catalog and workbench state, kept in the URL so reload and a shared link
 * restore them. `update` writes the given fields, removing those set to `undefined` or an empty
 * string, in one change that replaces the current history entry, as it did under `nuqs`.
 */
export function useTasksUrlState(): {
  search: TasksSearch;
  update: (changes: Partial<TasksSearch>) => void;
} {
  const search = tasksRoute.useSearch();
  const navigate = tasksRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<TasksSearch>) => {
      const cleaned: Partial<TasksSearch> = {};
      for (const [key, value] of Object.entries(changes)) {
        cleaned[key as keyof TasksSearch] = value || undefined;
      }
      void navigate({
        search: (prev) => ({ ...prev, ...cleaned }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  return { search, update };
}
