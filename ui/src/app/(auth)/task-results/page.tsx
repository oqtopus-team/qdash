"use client";

import { Suspense } from "react";

import { TaskResultsPageContent } from "@/components/features/task-results/TaskResultsPageContent";
import { TaskResultsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function TaskResultsPage() {
  return (
    <Suspense fallback={<TaskResultsPageSkeleton />}>
      <TaskResultsPageContent />
    </Suspense>
  );
}
