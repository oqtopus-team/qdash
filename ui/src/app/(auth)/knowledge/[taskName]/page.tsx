"use client";

import { Suspense } from "react";
import { useParams } from "next/navigation";
import { PageContainer } from "@/components/ui/PageContainer";
import { TaskKnowledgeDetailPage } from "@/components/features/knowledge/TaskKnowledgeDetailPage";
import { KnowledgeDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function TaskKnowledgeDetailRoute() {
  const params = useParams<{ taskName: string }>();
  return (
    <Suspense fallback={<KnowledgeDetailPageSkeleton />}>
      <PageContainer maxWidth>
        <TaskKnowledgeDetailPage taskName={params.taskName} />
      </PageContainer>
    </Suspense>
  );
}
