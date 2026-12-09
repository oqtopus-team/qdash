import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { AnalysisPageContent } from "@/features/analysis/AnalysisPageContent";
import { AnalysisPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { ANALYSIS_SEARCH_DEFAULTS, analysisSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/analysis")({
  validateSearch: analysisSearchSchema,
  search: { middlewares: [stripSearchParams(ANALYSIS_SEARCH_DEFAULTS)] },
  component: AnalyzePage,
});

function AnalyzePage() {
  return (
    <Suspense fallback={<AnalysisPageSkeleton />}>
      <AnalysisPageContent />
    </Suspense>
  );
}
