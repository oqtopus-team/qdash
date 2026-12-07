"use client";

import { Suspense } from "react";
import { TaskKnowledgePageContent } from "@/components/features/knowledge/TaskKnowledgePageContent";
import { KnowledgePageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function TaskKnowledgePage() {
  return (
    <Suspense fallback={<KnowledgePageSkeleton />}>
      <TaskKnowledgePageContent />
    </Suspense>
  );
}
