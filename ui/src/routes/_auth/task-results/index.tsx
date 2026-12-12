import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { TaskResultsPageContent } from "@/features/task-results/TaskResultsPageContent";
import { TaskResultsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchTaskResultsPage } from "@/features/task-results/taskResultsQuery";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/task-results/")({
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps }) =>
    startPagePrefetch(context.queryClient, deps, prefetchTaskResultsPage),
  component: TaskResultsPage,
});

function TaskResultsPage() {
  return (
    <Suspense fallback={<TaskResultsPageSkeleton />}>
      <TaskResultsPageContent />
    </Suspense>
  );
}
