import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { AnalysisPageContent } from "@/components/features/analysis/AnalysisPageContent";
import { AnalysisPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/analysis")({
  component: AnalyzePage,
});

function AnalyzePage() {
  return (
    <Suspense fallback={<AnalysisPageSkeleton />}>
      <AnalysisPageContent />
    </Suspense>
  );
}
