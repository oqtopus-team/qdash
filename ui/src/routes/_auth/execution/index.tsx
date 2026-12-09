import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { ExecutionPageContent } from "@/features/execution/ExecutionPageContent";
import { ExecutionPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchExecutionListPage } from "@/features/execution/executionListQueries";
import { EXECUTION_SEARCH_DEFAULTS, executionSearchSchema } from "@/hooks/url-state";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/execution/")({
  validateSearch: executionSearchSchema,
  search: { middlewares: [stripSearchParams(EXECUTION_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps }) =>
    startPagePrefetch(context.queryClient, deps, prefetchExecutionListPage),
  component: ExecutionPage,
});

function ExecutionPage() {
  return (
    <Suspense fallback={<ExecutionPageSkeleton />}>
      <ExecutionPageContent />
    </Suspense>
  );
}
