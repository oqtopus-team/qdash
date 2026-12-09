import { createFileRoute } from "@tanstack/react-router";

import { TasksPageContent } from "@/components/features/tasks/TasksPageContent";

export const Route = createFileRoute("/_auth/tasks")({
  component: TasksPage,
});

function TasksPage() {
  return <TasksPageContent />;
}
