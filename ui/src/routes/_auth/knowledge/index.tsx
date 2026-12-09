import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { TaskKnowledgePageContent } from "@/components/features/knowledge/TaskKnowledgePageContent";
import { KnowledgePageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/knowledge/")({
  component: TaskKnowledgePage,
});

function TaskKnowledgePage() {
  return (
    <Suspense fallback={<KnowledgePageSkeleton />}>
      <TaskKnowledgePageContent />
    </Suspense>
  );
}
