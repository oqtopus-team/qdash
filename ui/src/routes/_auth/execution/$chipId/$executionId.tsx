import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ExecutionDetailClient } from "@/components/features/execution/ExecutionClient";
import { ExecutionDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/execution/$chipId/$executionId")({
  component: ExecutionDetailPage,
});

function ExecutionDetailPage() {
  const { chipId, executionId } = Route.useParams();

  // The page reads the Executions list view it links back to from the query string.
  return (
    <Suspense fallback={<ExecutionDetailPageSkeleton />}>
      <ExecutionDetailClient chipId={chipId} executionId={executionId} />
    </Suspense>
  );
}
