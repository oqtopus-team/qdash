import { createFileRoute } from "@tanstack/react-router";

import { UserTasksPageContent } from "@/features/user-tasks/UserTasksPageContent";

export const Route = createFileRoute("/_auth/user-tasks")({
  component: UserTasksPage,
});

function UserTasksPage() {
  return <UserTasksPageContent />;
}
