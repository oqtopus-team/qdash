import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { AnalysisPageContent } from "@/features/analysis/AnalysisPageContent";
import { AnalysisPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchAnalysisPage } from "@/features/analysis/analysisPrefetch";
import { ANALYSIS_SEARCH_DEFAULTS, analysisSearchSchema } from "@/hooks/url-state";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/analysis")({
  validateSearch: analysisSearchSchema,
  search: { middlewares: [stripSearchParams(ANALYSIS_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDepsOn(),
  loader: ({ context, deps }) => startPagePrefetch(context.queryClient, deps, prefetchAnalysisPage),
  component: AnalyzePage,
});

function AnalyzePage() {
  return (
    <Suspense fallback={<AnalysisPageSkeleton />}>
      <AnalysisPageContent />
    </Suspense>
  );
}
