import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { PageContainer } from "@/components/ui/PageContainer";
import { TaskResultDetailPage } from "@/features/task-results/TaskResultDetailPage";
import { TaskResultDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchTaskResultDetailPage } from "@/features/task-results/taskResultDetailPrefetch";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/task-results/$taskId")({
  loaderDeps: prefetchLoaderDepsOn(),
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchTaskResultDetailPage(request, params.taskId),
    ),
  component: TaskResultDetailPageRoute,
});

function TaskResultDetailPageRoute() {
  const params = Route.useParams();

  return (
    <Suspense fallback={<TaskResultDetailPageSkeleton />}>
      <PageContainer maxWidth>
        <TaskResultDetailPage taskId={params.taskId} />
      </PageContainer>
    </Suspense>
  );
}
