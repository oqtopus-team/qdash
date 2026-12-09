import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { ExecutionPageContent } from "@/features/execution/ExecutionPageContent";
import { ExecutionPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { EXECUTION_SEARCH_DEFAULTS, executionSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/execution/")({
  validateSearch: executionSearchSchema,
  search: { middlewares: [stripSearchParams(EXECUTION_SEARCH_DEFAULTS)] },
  component: ExecutionPage,
});

function ExecutionPage() {
  return (
    <Suspense fallback={<ExecutionPageSkeleton />}>
      <ExecutionPageContent />
    </Suspense>
  );
}
