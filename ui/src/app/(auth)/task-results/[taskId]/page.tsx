"use client";

import { Suspense } from "react";
import { useParams } from "next/navigation";

import { PageContainer } from "@/components/ui/PageContainer";
import { TaskResultDetailPage } from "@/components/features/task-results/TaskResultDetailPage";
import { TaskResultDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function TaskResultDetailPageRoute() {
  const params = useParams<{ taskId: string }>();

  return (
    <Suspense fallback={<TaskResultDetailPageSkeleton />}>
      <PageContainer maxWidth>
        <TaskResultDetailPage taskId={params.taskId} />
      </PageContainer>
    </Suspense>
  );
}
