import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { PageContainer } from "@/components/ui/PageContainer";
import { TaskResultDetailPage } from "@/components/features/task-results/TaskResultDetailPage";
import { TaskResultDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/task-results/$taskId")({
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
