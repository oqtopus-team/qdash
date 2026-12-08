import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { EvaluationComparePageContent } from "@/components/features/evaluations/EvaluationComparePageContent";

export const Route = createFileRoute("/_auth/evaluations/compare")({
  component: EvaluationComparePage,
});

function EvaluationComparePage() {
  // The page reads its two runs from the query string.
  return (
    <Suspense fallback={null}>
      <EvaluationComparePageContent />
    </Suspense>
  );
}
