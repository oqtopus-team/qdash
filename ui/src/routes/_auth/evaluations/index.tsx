import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { EvaluationRunsPageContent } from "@/features/evaluations/EvaluationRunsPageContent";
import { EVALUATION_RUNS_SEARCH_DEFAULTS, evaluationRunsSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/evaluations/")({
  validateSearch: evaluationRunsSearchSchema,
  search: { middlewares: [stripSearchParams(EVALUATION_RUNS_SEARCH_DEFAULTS)] },
  component: EvaluationsPage,
});

function EvaluationsPage() {
  return <EvaluationRunsPageContent />;
}
