import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ExecutionDetailClient } from "@/features/execution/ExecutionClient";
import { ExecutionDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchExecutionDetailPage } from "@/features/execution/executionDetailPrefetch";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/execution/$chipId/$executionId")({
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchExecutionDetailPage(request, params.executionId),
    ),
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
