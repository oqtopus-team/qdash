import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { EvaluationRunsPageContent } from "@/features/evaluations/EvaluationRunsPageContent";
import { prefetchEvaluationRunsPage } from "@/features/evaluations/evaluationsPrefetch";
import { EVALUATION_RUNS_SEARCH_DEFAULTS, evaluationRunsSearchSchema } from "@/hooks/url-state";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/evaluations/")({
  validateSearch: evaluationRunsSearchSchema,
  search: { middlewares: [stripSearchParams(EVALUATION_RUNS_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDepsOn("scope", "chip", "task", "page"),
  loader: ({ context, deps }) =>
    startPagePrefetch(context.queryClient, deps, prefetchEvaluationRunsPage),
  component: EvaluationsPage,
});

function EvaluationsPage() {
  return <EvaluationRunsPageContent />;
}
