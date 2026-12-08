import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { TaskResultsPageContent } from "@/components/features/task-results/TaskResultsPageContent";
import { TaskResultsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/task-results/")({
  component: TaskResultsPage,
});

function TaskResultsPage() {
  return (
    <Suspense fallback={<TaskResultsPageSkeleton />}>
      <TaskResultsPageContent />
    </Suspense>
  );
}
