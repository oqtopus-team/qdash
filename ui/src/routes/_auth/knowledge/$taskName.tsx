import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { PageContainer } from "@/components/ui/PageContainer";
import { TaskKnowledgeDetailPage } from "@/components/features/knowledge/TaskKnowledgeDetailPage";
import { KnowledgeDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/knowledge/$taskName")({
  component: TaskKnowledgeDetailRoute,
});

function TaskKnowledgeDetailRoute() {
  const params = Route.useParams();
  return (
    <Suspense fallback={<KnowledgeDetailPageSkeleton />}>
      <PageContainer maxWidth>
        <TaskKnowledgeDetailPage taskName={params.taskName} />
      </PageContainer>
    </Suspense>
  );
}
