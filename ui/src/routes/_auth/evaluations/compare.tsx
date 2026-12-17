import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { EvaluationComparePageContent } from "@/features/evaluations/EvaluationComparePageContent";
import {
  EVALUATION_COMPARE_SEARCH_DEFAULTS,
  evaluationCompareSearchSchema,
} from "@/hooks/url-state/useEvaluationCompareUrlState";

export const Route = createFileRoute("/_auth/evaluations/compare")({
  validateSearch: evaluationCompareSearchSchema,
  search: { middlewares: [stripSearchParams(EVALUATION_COMPARE_SEARCH_DEFAULTS)] },
  component: EvaluationComparePage,
});

function EvaluationComparePage() {
  return (
    <Suspense fallback={null}>
      <EvaluationComparePageContent />
    </Suspense>
  );
}
