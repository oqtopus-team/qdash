import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { TasksPageContent } from "@/features/tasks/TasksPageContent";
import { TASKS_SEARCH_DEFAULTS, tasksSearchSchema } from "@/hooks/url-state/useTasksUrlState";

export const Route = createFileRoute("/_auth/tasks")({
  validateSearch: tasksSearchSchema,
  search: { middlewares: [stripSearchParams(TASKS_SEARCH_DEFAULTS)] },
  component: TasksPage,
});

function TasksPage() {
  return <TasksPageContent />;
}
