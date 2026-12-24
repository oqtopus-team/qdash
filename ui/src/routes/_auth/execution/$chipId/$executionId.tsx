import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { ExecutionDetailClient } from "@/features/execution/ExecutionClient";
import { ExecutionDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchExecutionDetailPage } from "@/features/execution/executionDetailPrefetch";
import {
  EXECUTION_DETAIL_SEARCH_DEFAULTS,
  executionDetailSearchSchema,
} from "@/hooks/url-state/useExecutionDetailUrlState";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/execution/$chipId/$executionId")({
  validateSearch: executionDetailSearchSchema,
  search: { middlewares: [stripSearchParams(EXECUTION_DETAIL_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchExecutionDetailPage(request, params.executionId),
    ),
  component: ExecutionDetailPage,
});

function ExecutionDetailPage() {
  const { chipId, executionId } = Route.useParams();

  return (
    <Suspense fallback={<ExecutionDetailPageSkeleton />}>
      <ExecutionDetailClient chipId={chipId} executionId={executionId} />
    </Suspense>
  );
}
