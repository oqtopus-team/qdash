import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ExecutionPageContent } from "@/components/features/execution/ExecutionPageContent";
import { ExecutionPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/execution/")({
  component: ExecutionPage,
});

function ExecutionPage() {
  return (
    <Suspense fallback={<ExecutionPageSkeleton />}>
      <ExecutionPageContent />
    </Suspense>
  );
}
